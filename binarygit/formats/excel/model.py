"""Internal structured model of an Excel workbook.

Design notes
------------
* Every object remembers which package it came from (``src``) so the writer
  can copy raw XML / style indices from the right place.
* Cells are compared by two independent *facets*:
    - content: value or formula (cached values of formulas are derived data
      and do not count as edits),
    - style:   the resolved, index-independent format description.
  This lets the merge engine combine "ours changed the value" with "theirs
  changed the colour" on the same cell without conflict.
"""

from __future__ import annotations

import hashlib
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

from binarygit.core.opc import Package
from binarygit.formats.excel.refs import ref as a1
from binarygit.formats.excel.styles import StyleSheet


_LOAD_LOCK = threading.RLock()

# one shared, read-only empty mapping instead of two empty dicts per cell
EMPTY: Mapping = MappingProxyType({})


@dataclass(slots=True)
class Cell:
    row: int
    col: int
    value: Any = None              # str | int | float | bool | None ; errors are "#N/A" strings
    vtype: str = "empty"           # number|string|bool|error|date|empty
    vraw: str | None = None        # raw <v> text (numbers are written back verbatim)
    formula: str | None = None     # formula text without leading '='
    fkind: str | None = None       # normal|array|dataTable|shared(expanded)
    fattrs: Mapping = EMPTY       # attributes of <f> for array/dataTable (shared read-only {} by default)
    rich: ET.Element | None = None               # <si>/<is> element when rich text
    style: int = 0                 # index into src workbook's cellXfs
    extra: Mapping = EMPTY        # cm / vm / ph attributes (shared read-only {} by default)
    src: Any = None                # owning Workbook (content)
    style_src: Any = None          # owning Workbook (style) - differs after facet merge
    origin: str | None = None      # merge output only: o|t|b|m (None = ours)

    @property
    def ref(self) -> str:
        return a1(self.row, self.col)

    @property
    def has_content(self) -> bool:
        return self.formula is not None or (self.value is not None and self.value != "")

    def content_key(self) -> tuple | None:
        if self.formula is not None:
            return ("f", self.formula.strip(), self.fkind if self.fkind in ("array", "dataTable") else "normal")
        if self.value is None or self.value == "":
            return None
        if self.vtype == "number":
            return ("n", float(self.value))
        if self.vtype == "string" and self.rich is not None:
            from binarygit.core.xmlutil import canon
            # without the wrapper tag: the same rich text is <is> inline and <si> in sharedStrings
            return ("s", self.value, canon(self.rich)[1:])
        return (self.vtype[0], self.value)

    def style_key(self) -> str:
        ss: StyleSheet = (self.style_src or self.src).styles
        return ss.key(self.style)

    def style_flat(self) -> dict:
        ss: StyleSheet = (self.style_src or self.src).styles
        return ss.resolved(self.style)

    def display(self) -> Any:
        if self.formula is not None:
            return "=" + self.formula
        return self.value

    def to_view(self) -> dict:
        d: dict = {"v": self.value if not isinstance(self.value, float) or self.value == self.value else None,
                   "t": self.vtype}
        if self.formula is not None:
            d["f"] = "=" + self.formula
        ss: StyleSheet = (self.style_src or self.src).styles
        fmt = ss.summary(self.style)
        if fmt:
            d["s"] = fmt
        return d

    def clone(self, **kw) -> "Cell":
        c = Cell(self.row, self.col, self.value, self.vtype, self.vraw, self.formula, self.fkind,
                 dict(self.fattrs) if self.fattrs else EMPTY, self.rich, self.style,
                 dict(self.extra) if self.extra else EMPTY, self.src,
                 self.style_src, self.origin)
        for k, v in kw.items():
            setattr(c, k, v)
        return c


@dataclass
class RuleSet:
    """A keyed sheet-level item (conditional format block, data validation)."""
    key: str                  # sqref
    sig: str                  # canonical content signature (index independent)
    desc: str                 # human readable
    elem: ET.Element          # raw element (from src package)
    src: Any = None


@dataclass
class Hyperlink:
    """A cell hyperlink.  External targets are resolved from the sheet's
    relationships so the link no longer depends on relationship ids."""
    ref: str
    url: str | None                    # external target (None for in-workbook links)
    attrs: dict = field(default_factory=dict)   # location / display / tooltip ... (no ref, no r:id)

    @property
    def sig(self) -> str:
        return repr((self.url, sorted(self.attrs.items())))

    @property
    def desc(self) -> str:
        return self.url or self.attrs.get("location", "") or self.attrs.get("display", "")

    def moved(self, ref: str) -> "Hyperlink":
        return Hyperlink(ref, self.url, dict(self.attrs))


@dataclass
class TableInfo:
    name: str
    ref: str
    columns: list[str]
    style: str | None
    part: str

    def sig(self) -> tuple:
        return (self.ref, tuple(self.columns), self.style)


@dataclass
class Sheet:
    name: str
    sheet_id: str
    rid: str
    part: str | None
    kind: str = "worksheet"     # worksheet | chartsheet | dialogsheet | macrosheet
    state: str = "visible"
    merged: set[str] = field(default_factory=set)
    cond_formats: dict[str, RuleSet] = field(default_factory=dict)
    validations: dict[str, RuleSet] = field(default_factory=dict)
    dv_attrs: dict = field(default_factory=dict)
    cols: dict[int, dict] = field(default_factory=dict)     # per-column attrs
    protection: dict | None = None
    tables: list[TableInfo] = field(default_factory=list)
    hyperlinks: dict[str, Hyperlink] = field(default_factory=dict)
    autofilter: ET.Element | None = None
    raw: bytes = b""
    skeleton: str = ""          # hash of the sheet XML minus modelled elements
    rels: bytes | None = None
    src: Any = None
    # cells and row attributes are parsed on first use (see parser._load_cells):
    # sheets that are identical in every version are then never parsed
    _cells: dict | None = field(default=None, repr=False, compare=False)
    _rows: dict | None = field(default=None, repr=False, compare=False)
    _loader: Any = field(default=None, repr=False, compare=False)

    def _ensure(self) -> None:
        if self._cells is None:
            with _LOAD_LOCK:
                if self._cells is None:
                    if self._loader is not None:
                        self._loader(self)
                    if self._cells is None:
                        self._cells, self._rows = {}, {}

    @property
    def cells(self) -> dict[tuple[int, int], Cell]:
        self._ensure()
        return self._cells

    @cells.setter
    def cells(self, value: dict) -> None:
        self._cells = value
        if self._rows is None:
            self._rows = {}

    @property
    def rows(self) -> dict[int, dict]:
        """Row attributes (ht, hidden, s, ...)."""
        self._ensure()
        return self._rows

    @rows.setter
    def rows(self, value: dict) -> None:
        self._ensure()
        self._rows = value

    @property
    def loaded(self) -> bool:
        return self._cells is not None

    @property
    def max_row(self) -> int:
        return max((r for r, _ in self.cells), default=0)

    @property
    def max_col(self) -> int:
        return max((c for _, c in self.cells), default=0)

    def content_equal(self, other: "Sheet") -> bool:
        if set(self.cells) != set(other.cells):
            return False
        for k, c in self.cells.items():
            o = other.cells[k]
            if c.content_key() != o.content_key() or c.style_key() != o.style_key():
                return False
        return (self.merged == other.merged
                and {k: v.sig for k, v in self.cond_formats.items()} == {k: v.sig for k, v in other.cond_formats.items()}
                and {k: v.sig for k, v in self.validations.items()} == {k: v.sig for k, v in other.validations.items()}
                and self.rows == other.rows and self.cols == other.cols
                and self.protection == other.protection and self.skeleton == other.skeleton
                and self.state == other.state)


@dataclass
class DefinedName:
    name: str
    scope: str | None          # sheet name for local names
    value: str
    attrs: dict = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str | None]:
        return (self.name.lower(), self.scope)

    def sig(self) -> tuple:
        return (self.value, tuple(sorted((k, v) for k, v in self.attrs.items() if k != "localSheetId")))


@dataclass
class Workbook:
    label: str
    package: Package
    fmt: str                    # xlsx | xlsm | xltx | xltm
    workbook_part: str
    workbook_xml: bytes
    sheets: list[Sheet] = field(default_factory=list)
    names: dict[tuple[str, str | None], DefinedName] = field(default_factory=dict)
    wb_props: dict = field(default_factory=dict)          # <workbookPr> attributes
    wb_protection: dict | None = None
    calc_props: dict = field(default_factory=dict)
    core_props: dict = field(default_factory=dict)        # docProps/core.xml
    styles: StyleSheet = None  # type: ignore[assignment]
    sst: list[tuple[str, ET.Element | None]] = field(default_factory=list)
    sst_part: str | None = None
    styles_part: str | None = None
    wb_rels: list = field(default_factory=list)
    wb_skeleton: str = ""       # workbook.xml minus modelled elements + non-sheet rels
    opaque_parts: dict[str, str] = field(default_factory=dict)   # path -> sha1
    features: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def sheet(self, name: str) -> Sheet | None:
        for s in self.sheets:
            if s.name == name:
                return s
        return None

    @property
    def has_macros(self) -> bool:
        return self.features.get("macros", 0) > 0


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()
