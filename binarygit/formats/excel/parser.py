"""Parse an .xlsx/.xlsm package into the structured ``Workbook`` model.

Parsing is read-only and never executes anything (VBA is just an opaque
binary part)."""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET

from binarygit.core.errors import CorruptFileError, UnsafeArchiveError, UnsupportedFormatError
from binarygit.core.opc import Package, parse_rels
from binarygit.core.xmlutil import (_DTD_RE, canon, decode_ooxml_text, local, normalize_encoding, parse_xml,
                                    root_nsmap, root_start_tag, splice_children)
from binarygit.formats.excel import formula as fx
from binarygit.formats.excel.model import (EMPTY, Cell, DefinedName, Hyperlink, RuleSet, Sheet, TableInfo, Workbook,
                                           sha1)
from binarygit.formats.excel.refs import col_index, parse_ref
from binarygit.formats.excel.refs import ref as a1_ref
from binarygit.formats.excel.styles import StyleSheet

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"

WORKSHEET_ORDER = [
    "sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData", "sheetCalcPr",
    "sheetProtection", "protectedRanges", "scenarios", "autoFilter", "sortState", "dataConsolidate",
    "customSheetViews", "mergeCells", "phoneticPr", "conditionalFormatting", "dataValidations",
    "hyperlinks", "printOptions", "pageMargins", "pageSetup", "headerFooter", "rowBreaks", "colBreaks",
    "customProperties", "cellWatches", "ignoredErrors", "smartTags", "drawing", "legacyDrawing",
    "legacyDrawingHF", "drawingHF", "picture", "oleObjects", "controls", "webPublishItems",
    "tableParts", "extLst",
]
WORKBOOK_ORDER = [
    "fileVersion", "fileSharing", "workbookPr", "workbookProtection", "bookViews", "sheets",
    "functionGroups", "externalReferences", "definedNames", "calcPr", "oleSize",
    "customWorkbookViews", "pivotCaches", "smartTagPr", "smartTagTypes", "webPublishing",
    "fileRecoveryPr", "webPublishObjects", "extLst",
]
# elements we model (and regenerate) - everything else is "skeleton"
SHEET_MODELLED = ["dimension", "cols", "sheetData", "sheetProtection", "mergeCells", "hyperlinks", "autoFilter",
                  "conditionalFormatting", "dataValidations"]
SHEET_VOLATILE = ["sheetViews"]          # selection / scroll position: ignored
WB_MODELLED = ["workbookPr", "workbookProtection", "sheets", "definedNames", "calcPr"]
WB_VOLATILE = ["bookViews", "fileVersion"]

SHEET_REL_TYPES = {"worksheet", "chartsheet", "dialogsheet", "macrosheet"}
_VOLATILE_CORE = {"modified", "lastModifiedBy", "revision", "lastPrinted"}
_INT_RE = re.compile(r"^-?\d+$")


def _num(text: str):
    if _INT_RE.match(text):
        try:
            return int(text)
        except ValueError:
            pass
    try:
        return float(text)
    except ValueError:
        return text


def _text_of(el: ET.Element) -> str:
    """Concatenate <t> descendants, skipping phonetic runs."""
    out = []
    for ch in el:
        ln = local(ch.tag)
        if ln == "t":
            out.append(ch.text or "")
        elif ln == "r":
            for t in ch:
                if local(t.tag) == "t":
                    out.append(t.text or "")
    return decode_ooxml_text("".join(out))


def _is_rich(el: ET.Element) -> bool:
    return any(local(ch.tag) in ("r", "rPh") for ch in el)


def load_workbook(data: bytes, label: str = "workbook") -> Workbook:
    pkg = Package.from_bytes(data, label)
    try:
        wb_part = pkg.main_part()
    except CorruptFileError:
        raise CorruptFileError(f"{label}: no workbook part found - not an Excel workbook") from None
    ct = pkg.content_type(wb_part) or ""
    if "spreadsheetml" not in ct and "ms-excel" not in ct:
        raise UnsupportedFormatError(f"{label}: main part is not a spreadsheet ({ct or 'unknown type'})")
    if "binary" in ct.lower():
        raise UnsupportedFormatError(f"{label}: .xlsb binary workbooks cannot be merged")
    fmt = "xlsm" if "macroEnabled" in ct else ("xltx" if "template" in ct else "xlsx")
    wb_xml = pkg.get(wb_part)
    if wb_xml is None:
        raise CorruptFileError(f"{label}: workbook part {wb_part} missing")
    wb = Workbook(label=label, package=pkg, fmt=fmt, workbook_part=wb_part, workbook_xml=wb_xml)
    root = parse_xml(wb_xml, wb_part)
    wb.wb_rels = pkg.rels(wb_part)
    rels = {r.id: r for r in wb.wb_rels}

    # styles & shared strings
    for r in wb.wb_rels:
        if r.short_type == "styles":
            wb.styles_part = pkg.resolve(wb_part, r.target)
        elif r.short_type == "sharedStrings":
            wb.sst_part = pkg.resolve(wb_part, r.target)
    wb.styles = StyleSheet(pkg.get(wb.styles_part) if wb.styles_part else None)
    if wb.sst_part and pkg.get(wb.sst_part):
        sroot = parse_xml(pkg.get(wb.sst_part), wb.sst_part)
        for si in sroot:
            if local(si.tag) == "si":
                wb.sst.append((_text_of(si), si if _is_rich(si) else None))

    # workbook.xml
    sheet_names: list[str] = []
    for el in root:
        ln = local(el.tag)
        if ln == "workbookPr":
            wb.wb_props = dict(el.attrib)
        elif ln == "workbookProtection":
            wb.wb_protection = dict(el.attrib)
        elif ln == "calcPr":
            wb.calc_props = dict(el.attrib)
        elif ln == "sheets":
            for sh in el:
                rid = sh.get(f"{{{NS_R}}}id", "")
                rel = rels.get(rid)
                part = pkg.resolve(wb_part, rel.target) if rel and rel.mode != "External" else None
                kind = rel.short_type if rel else "worksheet"
                s = Sheet(name=sh.get("name", ""), sheet_id=sh.get("sheetId", ""), rid=rid,
                          part=part, kind=kind if kind in SHEET_REL_TYPES else "worksheet",
                          state=sh.get("state", "visible"), src=wb)
                wb.sheets.append(s)
                sheet_names.append(s.name)
    for el in root:
        if local(el.tag) == "definedNames":
            for dn in el:
                attrs = dict(dn.attrib)
                scope = None
                if "localSheetId" in attrs:
                    try:
                        scope = sheet_names[int(attrs["localSheetId"])]
                    except (ValueError, IndexError):
                        scope = f"#{attrs['localSheetId']}"
                d = DefinedName(attrs.get("name", ""), scope, dn.text or "", attrs)
                wb.names[d.key] = d

    skel = splice_children(wb_xml, {k: [] for k in WB_MODELLED + WB_VOLATILE}, WORKBOOK_ORDER)
    non_sheet = sorted((r.type, r.target) for r in wb.wb_rels
                       if r.short_type not in SHEET_REL_TYPES | {"calcChain"})
    wb.wb_skeleton = sha1(skel + json.dumps(non_sheet).encode())

    for s in wb.sheets:
        if s.part is None:
            continue
        raw = pkg.get(s.part)
        if raw is None:
            wb.warnings.append(f"Sheet '{s.name}' references missing part {s.part}")
            continue
        s.raw = raw
        s.rels = pkg.get(pkg.rels_path(s.part))
        if s.kind == "worksheet":
            _parse_worksheet(wb, s)
        else:
            s.skeleton = sha1(raw + (s.rels or b""))

    # core properties
    for r in pkg.rels(""):
        if r.short_type == "core-properties":
            core = pkg.get(pkg.resolve("", r.target))
            if core:
                croot = parse_xml(core, "core.xml")
                for el in croot:
                    wb.core_props[local(el.tag)] = el.text or ""

    _scan_parts(wb)
    return wb


def _scan_parts(wb: Workbook) -> None:
    pkg = wb.package
    interpreted = {"[Content_Types].xml", wb.workbook_part, pkg.rels_path(wb.workbook_part)}
    if wb.sst_part:
        interpreted.add(wb.sst_part)
    if wb.styles_part:
        interpreted.add(wb.styles_part)
    for s in wb.sheets:
        if s.part:
            interpreted.add(s.part)
            interpreted.add(pkg.rels_path(s.part))
    for r in wb.wb_rels:
        if r.short_type == "calcChain":
            interpreted.add(pkg.resolve(wb.workbook_part, r.target))
    for r in pkg.rels(""):
        if r.short_type in ("core-properties", "extended-properties"):
            interpreted.add(pkg.resolve("", r.target))
    feats: dict[str, int] = {}
    for name, blob in pkg.parts.items():
        low = name.lower()
        if low.endswith("vbaproject.bin"):
            feats["macros"] = feats.get("macros", 0) + 1
        elif "/charts/chart" in low and low.endswith(".xml"):
            feats["charts"] = feats.get("charts", 0) + 1
        elif "/media/" in low:
            feats["images"] = feats.get("images", 0) + 1
        elif "/pivottables/" in low and low.endswith(".xml"):
            feats["pivot_tables"] = feats.get("pivot_tables", 0) + 1
        elif "/externallinks/" in low and low.endswith(".xml"):
            feats["external_links"] = feats.get("external_links", 0) + 1
        elif "/tables/" in low and low.endswith(".xml"):
            feats["tables"] = feats.get("tables", 0) + 1
        elif "/comments" in low and low.endswith(".xml"):
            feats["comments"] = feats.get("comments", 0) + 1
        elif "/slicers/" in low:
            feats["slicers"] = feats.get("slicers", 0) + 1
        if name not in interpreted:
            wb.opaque_parts[name] = sha1(blob)
    wb.features = feats


def _main_ns(data: bytes) -> str:
    """'{uri}' of the root element (transitional or strict SpreadsheetML)."""
    s, e = root_start_tag(data)
    name = data[s + 1:e].split(None, 1)[0].rstrip(b">/").decode()
    prefix = name.split(":", 1)[0] if ":" in name else ""
    for uri, p in root_nsmap(data).items():
        if p == prefix:
            return "{" + uri + "}"
    return ""


_SHEETDATA_RE = re.compile(rb"<((?:[\w.-]+:)?)sheetData\b")


def _without_sheetdata(data: bytes) -> bytes:
    """The worksheet XML with <sheetData> cut out by a byte search (it is by
    far the largest element and irrelevant for the layout fingerprint)."""
    m = _SHEETDATA_RE.search(data)
    if not m:
        return data
    close = b"</" + m.group(1) + b"sheetData>"
    end = data.find(close, m.end())
    if end < 0:
        tag_end = data.find(b">", m.end())
        if tag_end > 0 and data[tag_end - 1:tag_end] == b"/":
            return data[:m.start()] + data[tag_end + 1:]
        return data
    return data[:m.start()] + data[end + len(close):]


def _parse_worksheet(wb: Workbook, s: Sheet) -> None:
    """Everything but the cells: layout elements, rules, tables, fingerprint.
    The cells (and row attributes) are parsed on first use (_load_cells)."""
    pkg = wb.package
    data = normalize_encoding(s.raw)
    if _DTD_RE.search(data):
        raise UnsafeArchiveError(f"XML part '{s.part}' contains a DTD/entity declaration; refusing to parse it")
    ns = _main_ns(data)
    t_sd = ns + "sheetData"
    rest = _without_sheetdata(data)
    try:
        root = ET.fromstring(rest)
    except ET.ParseError as exc:
        raise CorruptFileError(f"Malformed XML in part '{s.part}': {exc}") from exc
    for el in root:
        if el.tag != t_sd:
            _parse_sheet_child(el, local(el.tag), s, wb)
    s._loader = _load_cells
    skel = splice_children(rest, {k: [] for k in SHEET_MODELLED + SHEET_VOLATILE}, WORKSHEET_ORDER)
    s.skeleton = sha1(skel + rels_signature(s.rels))

    # tables
    if s.part:
        for r in pkg.rels(s.part):
            if r.short_type == "table":
                tpart = pkg.resolve(s.part, r.target)
                tdata = pkg.get(tpart)
                if not tdata:
                    continue
                troot = parse_xml(tdata, tpart)
                cols = []
                style = None
                for ch in troot:
                    if local(ch.tag) == "tableColumns":
                        cols = [c.get("name", "") for c in ch]
                    elif local(ch.tag) == "tableStyleInfo":
                        style = ch.get("name")
                s.tables.append(TableInfo(troot.get("displayName") or troot.get("name", ""),
                                          troot.get("ref", ""), cols, style, tpart))


_NO_REF_CELL = re.compile(rb"<(?:[\w.-]+:)?c(?=[\s>/])(?![^>]*\sr=)")
_MISSING = object()


def read_cell(s: Sheet, row: int, col: int):
    """One cell straight from the sheet XML, without parsing the sheet.
    Returns the Cell, None for an empty cell, or ``_MISSING`` when the fast
    path does not apply (shared formula, cells without references, ...) and
    the caller must use ``s.cells``."""
    if s.loaded:
        return s.cells.get((row, col))
    data = s.raw
    ref = a1_ref(row, col).encode()
    m = re.search(rb'<((?:[\w.-]+:)?)c\s(?:[^>]*\s)?r="' + ref + rb'"', data)
    if m is None:
        if _NO_REF_CELL.search(data):
            return _MISSING                  # cells without r="": positions need the full parse
        return None
    start = m.start()
    head_end = data.find(b">", m.end())
    if head_end < 0:
        return _MISSING
    if data[head_end - 1:head_end] == b"/":
        end = head_end + 1
    else:
        close = b"</" + m.group(1) + b"c>"
        end = data.find(close, head_end)
        if end < 0:
            return _MISSING
        end += len(close)
    frag = data[start:end]
    if b'"shared"' in frag:
        return _MISSING                      # shared formula: the text lives in another cell
    # the fragment needs the sheet's main namespace declared to parse on its own
    ns = _main_ns(data)
    prefix = m.group(1)[:-1].decode() if m.group(1) else ""
    decl = f' xmlns{":" + prefix if prefix else ""}="{ns.strip("{}")}"'.encode()
    try:
        el = ET.fromstring(frag.replace(b"<" + m.group(1) + b"c", b"<" + m.group(1) + b"c" + decl, 1))
    except ET.ParseError:
        return _MISSING
    cell = _parse_cell(el, row, col, s.src.sst, {}, s.src, (ns + "v", ns + "f", ns + "is"))
    return cell if cell.has_content else None


def _load_cells(s: Sheet) -> None:
    """Streaming parse of <sheetData>: each row is processed when it closes
    and then cleared, so memory does not grow with the whole sheet tree; only
    "end" events are requested to keep the per-element overhead low."""
    wb = s.src
    data = normalize_encoding(s.raw)
    ns = _main_ns(data)
    t_row, t_c = ns + "row", ns + "c"
    tags = (ns + "v", ns + "f", ns + "is")
    sst = wb.sst
    shared: dict[str, tuple[str, int, int]] = {}
    cells: dict = {}
    rows: dict = {}
    cur_row = 0
    try:
        for _ev, el in ET.iterparse(io.BytesIO(data), events=("end",)):
            if el.tag != t_row:
                continue
            a = el.attrib
            r_attr = a.get("r")
            cur_row = int(r_attr) if r_attr else cur_row + 1
            row_str = str(cur_row)
            if len(a) > (1 if r_attr else 0):
                attrs = {k: v for k, v in a.items() if k != "r" and k != "spans"}
                if attrs:
                    rows[cur_row] = attrs
            cur_col = 0
            for c in el:
                if c.tag != t_c:
                    continue
                ref = c.get("r")
                if ref:
                    letters = ref[: -len(row_str)] if ref.endswith(row_str) else ""
                    if letters.isalpha():
                        rr, cc = cur_row, col_index(letters)
                    else:
                        rr, cc = parse_ref(ref)
                else:
                    rr, cc = cur_row, cur_col + 1
                cur_col = cc
                cells[(rr, cc)] = _parse_cell(c, rr, cc, sst, shared, wb, tags)
            el.clear()
    except ET.ParseError as exc:
        raise CorruptFileError(f"Malformed XML in part '{s.part}': {exc}") from exc
    s._cells, s._rows = cells, rows


def _parse_sheet_child(el: ET.Element, ln: str, s: Sheet, wb: Workbook) -> None:
    """Top-level worksheet elements other than sheetData."""
    if ln == "cols":
        for col in el:
            if local(col.tag) != "col":
                continue
            try:
                lo, hi = int(col.get("min", "0")), int(col.get("max", "0"))
            except ValueError:
                continue
            attrs = {k: v for k, v in col.attrib.items() if k not in ("min", "max")}
            if hi - lo > 16384:
                continue
            for i in range(lo, hi + 1):
                s.cols[i] = dict(attrs)
    elif ln == "mergeCells":
        for m in el:
            if m.get("ref"):
                s.merged.add(m.get("ref"))
    elif ln == "hyperlinks":
        rels = {r.id: r for r in parse_rels(s.rels, "sheet rels")} if s.rels else {}
        for h in el:
            if local(h.tag) != "hyperlink" or not h.get("ref"):
                continue
            rid = h.get(f"{{{NS_R}}}id")
            url = rels[rid].target if rid in rels else None
            attrs = {k: v for k, v in h.attrib.items() if k != "ref" and not k.startswith("{")}
            s.hyperlinks[h.get("ref")] = Hyperlink(h.get("ref"), url, attrs)
    elif ln == "autoFilter":
        s.autofilter = el
    elif ln == "sheetProtection":
        s.protection = dict(el.attrib)
    elif ln == "conditionalFormatting":
        sq = el.get("sqref", "")
        if sq in s.cond_formats:   # several blocks with the same range: combine
            prev = s.cond_formats[sq]
            for rule in list(el):
                prev.elem.append(rule)
            prev.sig, prev.desc = cf_signature(prev.elem, wb)
        else:
            sig, desc = cf_signature(el, wb)
            s.cond_formats[sq] = RuleSet(sq, sig, desc, el, wb)
    elif ln == "dataValidations":
        s.dv_attrs = {k: v for k, v in el.attrib.items() if k != "count"}
        for dv in el:
            if local(dv.tag) != "dataValidation":
                continue
            sq = dv.get("sqref", "")
            sig, desc = dv_signature(dv)
            s.validations[sq] = RuleSet(sq, sig, desc, dv, wb)


def rels_signature(rels: bytes | None) -> bytes:
    """Sheet relationships minus hyperlinks (those are modelled separately)."""
    if not rels:
        return b""
    items = sorted((r.id, r.type, r.target, r.mode) for r in parse_rels(rels, "sheet rels")
                   if r.short_type != "hyperlink")
    return json.dumps(items).encode() if items else b""


def cf_signature(el: ET.Element, wb: Workbook) -> tuple[str, str]:
    """Index-independent signature + description of a conditionalFormatting
    block (rule priority and dxf index excluded; the dxf is resolved)."""
    rules = []
    descs = []
    for rule in el:
        if local(rule.tag) != "cfRule":
            continue
        attrs = {k: v for k, v in rule.attrib.items() if k not in ("priority", "dxfId")}
        dxf = wb.styles.dxf_flat(int(rule.get("dxfId"))) if rule.get("dxfId", "").isdigit() else {}
        kids = [canon(ch) for ch in rule]
        rules.append((sorted(attrs.items()), sorted(dxf.items()), kids))
        formulas = [ch.text or "" for ch in rule if local(ch.tag) == "formula"]
        d = rule.get("type", "?")
        if rule.get("operator"):
            d += f" {rule.get('operator')}"
        if formulas:
            d += " " + ", ".join(formulas)
        if dxf:
            d += " [" + ", ".join(f"{k[4:]}={v}" for k, v in list(dxf.items())[:3]) + "]"
        descs.append(d)
    return json.dumps([el.get("pivot"), rules], sort_keys=True, default=str), "; ".join(descs)


def dv_signature(dv: ET.Element) -> tuple[str, str]:
    attrs = {k: v for k, v in dv.attrib.items() if k != "sqref"}
    forms = {local(ch.tag): ch.text or "" for ch in dv}
    sig = json.dumps([sorted(attrs.items()), sorted(forms.items())])
    desc = f"{attrs.get('type', 'any')} {attrs.get('operator', '')} " + " ".join(f"{k}={v}" for k, v in sorted(forms.items()))
    return sig, desc.strip()


def _parse_cell(c: ET.Element, row: int, col: int, sst, shared, wb: Workbook,
                tags: tuple[str, str, str] | None = None) -> Cell:
    a = c.attrib
    t = a.get("t", "n")
    s_attr = a.get("s")
    try:
        style = int(s_attr) if s_attr else 0
    except ValueError:
        style = 0
    cell = Cell(row, col, style=style, src=wb)
    if len(a) > 3 or ("cm" in a or "vm" in a or "ph" in a):
        cell.extra = {k: a[k] for k in ("cm", "vm", "ph") if k in a} or EMPTY
    v_el = f_el = is_el = None
    if tags is None:
        for ch in c:
            ln = local(ch.tag)
            if ln == "v":
                v_el = ch
            elif ln == "f":
                f_el = ch
            elif ln == "is":
                is_el = ch
    else:
        tv, tf, ti = tags
        for ch in c:
            tag = ch.tag
            if tag == tv:
                v_el = ch
            elif tag == tf:
                f_el = ch
            elif tag == ti:
                is_el = ch
    if f_el is not None:
        ftype = f_el.get("t", "normal")
        text = f_el.text
        if ftype == "shared":
            si = f_el.get("si", "")
            if text:
                shared[si] = (text, row, col)
                cell.formula = text
            elif si in shared:
                base, br, bc = shared[si]
                cell.formula = fx.shift_relative(base, row - br, col - bc)
            cell.fkind = "normal"
        else:
            cell.formula = text or ""
            cell.fkind = ftype
            if ftype in ("array", "dataTable"):
                cell.fattrs = {k: v for k, v in f_el.attrib.items()}
    vtext = v_el.text if v_el is not None else None
    if t == "n":
        if vtext is not None and vtext != "":
            cell.value, cell.vtype, cell.vraw = _num(vtext), "number", vtext
    elif t == "s":
        try:
            txt, rich = sst[int(vtext)]
        except (TypeError, ValueError, IndexError):
            txt, rich = "", None
        cell.value, cell.vtype, cell.rich = txt, "string", rich
    elif t == "inlineStr":
        if is_el is not None:
            cell.value, cell.vtype = _text_of(is_el), "string"
            cell.rich = is_el if _is_rich(is_el) else None
    elif t == "str":
        cell.value, cell.vtype = decode_ooxml_text(vtext or ""), "string"
    elif t == "b":
        cell.value, cell.vtype = vtext in ("1", "true"), "bool"
    elif t == "e":
        cell.value, cell.vtype = vtext or "#VALUE!", "error"
    elif t == "d":
        cell.value, cell.vtype = vtext, "date"
    else:
        if vtext is not None and vtext != "":
            cell.value, cell.vtype, cell.vraw = _num(vtext), "number", vtext
    return cell


def norm_row_attrs(attrs: dict | None, wb: Workbook) -> dict:
    """Index-independent comparable form of row/col attributes."""
    if not attrs:
        return {}
    out = {}
    for k, v in attrs.items():
        if k.startswith("{"):
            continue
        if k in ("s", "style"):
            try:
                out[k] = wb.styles.key(int(v))
            except ValueError:
                out[k] = v
        elif k in ("ht", "width"):
            try:
                out[k] = round(float(v), 2)
            except ValueError:
                out[k] = v
        else:
            out[k] = v
    return out
