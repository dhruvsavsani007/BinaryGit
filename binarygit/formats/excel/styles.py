"""styles.xml model.

* ``StyleSheet.resolved(idx)`` -> flattened, index-independent description of
  a cell format (``font.b``, ``fill.patternFill.fgColor.rgb``, ``numFmt`` ...).
* ``StyleImporter`` copies cell formats / differential formats from another
  workbook's stylesheet into a target stylesheet (deduplicating), so merged
  cells keep their formatting, and splices the result back into styles.xml
  without disturbing anything it does not understand.
"""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET

from binarygit.core.xmlutil import (canon, flatten, local, parse_xml, root_nsmap, serialize,
                                    splice_children)

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

BUILTIN_NUMFMTS = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%",
    11: "0.00E+00", 12: "# ?/?", 13: "# ??/??", 14: "mm-dd-yy", 15: "d-mmm-yy", 16: "d-mmm",
    17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss",
    22: "m/d/yy h:mm", 37: "#,##0 ;(#,##0)", 38: "#,##0 ;[Red](#,##0)",
    39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;[Red](#,##0.00)", 45: "mm:ss",
    46: "[h]:mm:ss", 47: "mmss.0", 48: "##0.0E+0", 49: "@",
}

STYLE_ORDER = ["numFmts", "fonts", "fills", "borders", "cellStyleXfs", "cellXfs",
               "cellStyles", "dxfs", "tableStyles", "colors", "extLst"]

_XF_SKIP = frozenset({"applyNumberFormat", "applyFont", "applyFill", "applyBorder",
                      "applyAlignment", "applyProtection", "xfId", "numFmtId", "fontId",
                      "fillId", "borderId", "quotePrefix_"})

_EMPTY_STYLES = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                 f'<styleSheet xmlns="{NS}"><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                 f'<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                 f'<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                 f'<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                 f'<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
                 f'</styleSheet>').encode()


def _children(root: ET.Element, name: str) -> list[ET.Element]:
    for el in root:
        if local(el.tag) == name:
            return list(el)
    return []


class StyleSheet:
    def __init__(self, data: bytes | None):
        self.data = data or _EMPTY_STYLES
        self.root = parse_xml(self.data, "styles.xml")
        self.numfmts: dict[int, str] = dict(BUILTIN_NUMFMTS)
        for el in _children(self.root, "numFmts"):
            try:
                self.numfmts[int(el.get("numFmtId", "0"))] = el.get("formatCode", "")
            except ValueError:
                pass
        self.fonts = _children(self.root, "fonts")
        self.fills = _children(self.root, "fills")
        self.borders = _children(self.root, "borders")
        self.cell_style_xfs = _children(self.root, "cellStyleXfs")
        self.cell_xfs = _children(self.root, "cellXfs")
        self.dxfs = _children(self.root, "dxfs")
        self._resolved: dict[int, dict[str, str]] = {}
        self._keys: dict[int, str] = {}
        self._default_key: str | None = None

    # ---- resolution ---------------------------------------------------
    def numfmt(self, idx: int) -> str:
        xf = self._xf(idx)
        if xf is None:
            return "General"
        try:
            return self.numfmts.get(int(xf.get("numFmtId", "0")), "General")
        except ValueError:
            return "General"

    def _xf(self, idx: int) -> ET.Element | None:
        if 0 <= idx < len(self.cell_xfs):
            return self.cell_xfs[idx]
        return self.cell_xfs[0] if self.cell_xfs else None

    @staticmethod
    def _pick(lst: list[ET.Element], attr: str | None) -> ET.Element | None:
        try:
            i = int(attr or "0")
        except ValueError:
            return None
        return lst[i] if 0 <= i < len(lst) else None

    def resolved(self, idx: int) -> dict[str, str]:
        if idx in self._resolved:
            return self._resolved[idx]
        xf = self._xf(idx)
        out: dict[str, str] = {}
        if xf is not None:
            out["numFmt"] = self.numfmt(idx)
            out.update(flatten(self._pick(self.fonts, xf.get("fontId")), "font"))
            out.update(flatten(self._pick(self.fills, xf.get("fillId")), "fill"))
            out.update(flatten(self._pick(self.borders, xf.get("borderId")), "border"))
            for k, v in xf.attrib.items():
                if k not in _XF_SKIP:
                    out[f"xf.{k}"] = v
            for ch in xf:
                ln = local(ch.tag)
                if ln in ("alignment", "protection"):
                    out.update(flatten(ch, ln))
        # normalise "empty" font sub-elements so <b/> and <b val="1"/> compare equal
        for k in list(out):
            if k.endswith(".val") and out[k] in ("1", "true"):
                base = k[:-4]
                if base.startswith("font.") and base.count(".") == 1:
                    out[base] = "1"
                    del out[k]
        self._resolved[idx] = out
        return out

    def key(self, idx: int) -> str:
        if idx not in self._keys:
            self._keys[idx] = json.dumps(self.resolved(idx), sort_keys=True)
        return self._keys[idx]

    @property
    def default_key(self) -> str:
        if self._default_key is None:
            self._default_key = self.key(0)
        return self._default_key

    def dxf_flat(self, idx: int | None) -> dict[str, str]:
        if idx is None or not (0 <= idx < len(self.dxfs)):
            return {}
        return flatten(self.dxfs[idx], "dxf")

    def summary(self, idx: int) -> dict:
        """Small rendering hints for the UI grid."""
        r = self.resolved(idx)
        out = {}
        if r.get("font.b"):
            out["b"] = True
        if r.get("font.i"):
            out["i"] = True
        if r.get("font.u") or r.get("font.u.val"):
            out["u"] = True
        if "font.color.rgb" in r:
            out["color"] = "#" + r["font.color.rgb"][-6:]
        fg = r.get("fill.patternFill.fgColor.rgb")
        if fg and r.get("fill.patternFill.patternType", "solid") != "none":
            out["bg"] = "#" + fg[-6:]
        nf = r.get("numFmt", "General")
        if nf != "General":
            out["nf"] = nf
        if r.get("alignment.horizontal"):
            out["align"] = r["alignment.horizontal"]
        return out


def style_delta(a: dict[str, str], b: dict[str, str]) -> dict[str, list]:
    keys = sorted(set(a) | set(b))
    return {k: [a.get(k), b.get(k)] for k in keys if a.get(k) != b.get(k)}


class StyleImporter:
    """Imports formats from foreign stylesheets into ``target``."""

    def __init__(self, target: StyleSheet):
        self.t = target
        self.nsmap = root_nsmap(target.data)
        self.dirty = False
        self._xf_index: dict[tuple, int] | None = None
        self._font_idx = {canon(e): i for i, e in enumerate(target.fonts)}
        self._fill_idx = {canon(e): i for i, e in enumerate(target.fills)}
        self._border_idx = {canon(e): i for i, e in enumerate(target.borders)}
        self._dxf_idx = {canon(e): i for i, e in enumerate(target.dxfs)}
        self._numfmt_by_code = {v: k for k, v in target.numfmts.items() if k >= 164}
        self._new_numfmts: dict[int, str] = {}
        self._cache: dict[tuple[int, int], int] = {}
        self._dxf_cache: dict[tuple[int, int], int] = {}

    # signature of an xf in terms of *content*, independent of indices
    @staticmethod
    def _xf_sig(ss: StyleSheet, idx: int) -> tuple:
        xf = ss._xf(idx)
        if xf is None:
            return ()
        attrs = tuple(sorted((k, v) for k, v in xf.attrib.items()
                             if k not in ("numFmtId", "fontId", "fillId", "borderId", "xfId")))
        return (ss.numfmt(idx),
                canon(StyleSheet._pick(ss.fonts, xf.get("fontId"))),
                canon(StyleSheet._pick(ss.fills, xf.get("fillId"))),
                canon(StyleSheet._pick(ss.borders, xf.get("borderId"))),
                attrs, tuple(canon(c) for c in xf))

    def import_xf(self, src: StyleSheet, idx: int) -> int:
        if src is self.t:
            return idx if 0 <= idx < len(self.t.cell_xfs) else 0
        ck = (id(src), idx)
        if ck in self._cache:
            return self._cache[ck]
        if self._xf_index is None:
            self._xf_index = {}
            for i in range(len(self.t.cell_xfs)):
                self._xf_index.setdefault(self._xf_sig(self.t, i), i)
        sig = self._xf_sig(src, idx)
        if sig in self._xf_index:
            self._cache[ck] = self._xf_index[sig]
            return self._cache[ck]
        xf = src._xf(idx)
        if xf is None:
            return 0
        new = copy.deepcopy(xf)
        new.set("numFmtId", str(self._numfmt_id(src.numfmt(idx))))
        new.set("fontId", str(self._add(self.t.fonts, self._font_idx, StyleSheet._pick(src.fonts, xf.get("fontId")))))
        new.set("fillId", str(self._add(self.t.fills, self._fill_idx, StyleSheet._pick(src.fills, xf.get("fillId")))))
        new.set("borderId", str(self._add(self.t.borders, self._border_idx, StyleSheet._pick(src.borders, xf.get("borderId")))))
        new.set("xfId", "0")
        self.t.cell_xfs.append(new)
        i = len(self.t.cell_xfs) - 1
        self._xf_index[sig] = i
        self._cache[ck] = i
        self.t._resolved.pop(i, None)
        self.t._keys.pop(i, None)
        self.dirty = True
        return i

    def import_dxf(self, src: StyleSheet, idx: int) -> int:
        if src is self.t:
            return idx
        ck = (id(src), idx)
        if ck in self._dxf_cache:
            return self._dxf_cache[ck]
        el = src.dxfs[idx] if 0 <= idx < len(src.dxfs) else None
        if el is None:
            return idx
        c = canon(el)
        if c in self._dxf_idx:
            res = self._dxf_idx[c]
        else:
            self.t.dxfs.append(copy.deepcopy(el))
            res = len(self.t.dxfs) - 1
            self._dxf_idx[c] = res
            self.dirty = True
        self._dxf_cache[ck] = res
        return res

    def _add(self, lst: list[ET.Element], index: dict, el: ET.Element | None) -> int:
        if el is None:
            return 0
        c = canon(el)
        if c in index:
            return index[c]
        lst.append(copy.deepcopy(el))
        index[c] = len(lst) - 1
        self.dirty = True
        return len(lst) - 1

    def _numfmt_id(self, code: str) -> int:
        for k, v in BUILTIN_NUMFMTS.items():
            if v == code:
                return k
        if code in self._numfmt_by_code:
            return self._numfmt_by_code[code]
        nid = max([163] + [k for k in self.t.numfmts if k >= 164]) + 1
        self.t.numfmts[nid] = code
        self._numfmt_by_code[code] = nid
        self._new_numfmts[nid] = code
        self.dirty = True
        return nid

    # ---- output -------------------------------------------------------
    def to_bytes(self) -> bytes:
        if not self.dirty:
            return self.t.data
        p = self.nsmap.get(NS, "")
        pre = f"{p}:" if p else ""

        def wrap(name: str, items: list[ET.Element]) -> list[str]:
            if not items:
                return []
            body = "".join(serialize(e, self.nsmap) for e in items)
            return [f'<{pre}{name} count="{len(items)}">{body}</{pre}{name}>']

        custom = sorted((k, v) for k, v in self.t.numfmts.items() if k >= 164)
        numfmt_xml = []
        if custom:
            from binarygit.core.xmlutil import escape_attr
            body = "".join(f'<{pre}numFmt numFmtId="{k}" formatCode="{escape_attr(v)}"/>' for k, v in custom)
            numfmt_xml = [f'<{pre}numFmts count="{len(custom)}">{body}</{pre}numFmts>']
        repl = {
            "fonts": wrap("fonts", self.t.fonts),
            "fills": wrap("fills", self.t.fills),
            "borders": wrap("borders", self.t.borders),
            "cellXfs": wrap("cellXfs", self.t.cell_xfs),
        }
        if self._new_numfmts:
            repl["numFmts"] = numfmt_xml
        if self.t.dxfs:
            repl["dxfs"] = wrap("dxfs", self.t.dxfs)
        return splice_children(self.t.data, repl, STYLE_ORDER)
