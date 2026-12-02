"""Open Packaging Conventions (OPC) container: the ZIP layer underneath
xlsx/xlsm/docx/pptx.  Reading is hardened against zip bombs, path traversal,
encrypted entries and password-protected (CFB-wrapped) documents."""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass

from binarygit.core.errors import CorruptFileError, PasswordProtectedError, UnsafeArchiveError, UnsupportedFormatError
from binarygit.core.xmlutil import escape_attr, parse_xml, local

CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
CT_PART = "[Content_Types].xml"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_OFFICE_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"

MAX_TOTAL_UNCOMPRESSED = 1 << 30      # 1 GiB
MAX_PART_UNCOMPRESSED = 512 << 20     # 512 MiB
MAX_RATIO = 250                       # compression ratio considered a bomb
MAX_PARTS = 50_000

_BAD_NAME = re.compile(r"(^|/)\.\.(/|$)|^/|\\|^[A-Za-z]:|\x00")


@dataclass
class Rel:
    id: str
    type: str
    target: str
    mode: str = "Internal"

    @property
    def short_type(self) -> str:
        return self.type.rsplit("/", 1)[-1]


def part_ext(name: str) -> str:
    """OPC extension of a part name ('_rels/.rels' -> 'rels')."""
    base = name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[1].lower() if "." in base else ""


def check_part_name(name: str) -> None:
    if _BAD_NAME.search(name):
        raise UnsafeArchiveError(f"Unsafe path inside archive: {name!r}")


def sniff(data: bytes) -> str:
    """'zip' | 'cfb' | 'unknown'."""
    if data[:4] == b"PK\x03\x04" or data[:4] == b"PK\x05\x06":
        return "zip"
    if data[:8] == CFB_MAGIC:
        return "cfb"
    return "unknown"


def cfb_is_encrypted_ooxml(data: bytes) -> bool:
    return "EncryptedPackage".encode("utf-16-le") in data[:1 << 20] or \
        "EncryptionInfo".encode("utf-16-le") in data[:1 << 20]


class Package:
    def __init__(self, parts: dict[str, bytes], order: list[str] | None = None):
        self.parts = parts
        self.order = order or list(parts)
        self._lower = {k.lower(): k for k in parts}

    # ---- loading ------------------------------------------------------
    @classmethod
    def from_bytes(cls, data: bytes, name: str = "file", require_ct: bool = True) -> "Package":
        """Read a ZIP package with all safety limits.  ``require_ct=False``
        accepts ZIP formats other than Open XML (ODF has no [Content_Types].xml)."""
        kind = sniff(data)
        if kind == "cfb":
            if cfb_is_encrypted_ooxml(data):
                raise PasswordProtectedError(f"{name} is password-protected (encrypted); it cannot be inspected without the password")
            raise UnsupportedFormatError(f"{name} is a legacy binary (OLE/CFB) file, not an Open XML package")
        if kind != "zip":
            if not data:
                raise CorruptFileError(f"{name} is empty")
            raise CorruptFileError(f"{name} is not a valid Open XML package (not a ZIP archive)")
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError) as exc:
            raise CorruptFileError(f"{name} is corrupt: {exc}") from exc
        with zf:
            return cls._read_zip(zf, name, require_ct)

    @classmethod
    def _read_zip(cls, zf: zipfile.ZipFile, name: str, require_ct: bool = True) -> "Package":
        infos = zf.infolist()
        if len(infos) > MAX_PARTS:
            raise UnsafeArchiveError(f"{name} contains too many entries ({len(infos)})")
        parts: dict[str, bytes] = {}
        order: list[str] = []
        total = 0
        seen_lower: set[str] = set()
        for info in infos:
            n = info.filename
            if n.endswith("/"):
                continue
            check_part_name(n)
            if n.lower() in seen_lower:
                raise UnsafeArchiveError(f"Duplicate part name in archive: {n!r}")
            seen_lower.add(n.lower())
            if info.flag_bits & 0x1:
                raise PasswordProtectedError(f"{name} contains encrypted entries")
            if info.file_size > MAX_PART_UNCOMPRESSED:
                raise UnsafeArchiveError(f"Part {n} is too large ({info.file_size} bytes)")
            total += info.file_size
            if total > MAX_TOTAL_UNCOMPRESSED:
                raise UnsafeArchiveError(f"{name} expands to more than {MAX_TOTAL_UNCOMPRESSED} bytes")
            if info.compress_size and info.file_size > (8 << 20) and info.file_size / info.compress_size > MAX_RATIO:
                raise UnsafeArchiveError(f"Part {n} has a suspicious compression ratio (possible zip bomb)")
            try:
                with zf.open(info) as fh:
                    blob = fh.read(info.file_size + 1)
            except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
                raise CorruptFileError(f"{name}: cannot read part {n}: {exc}") from exc
            if len(blob) > info.file_size:
                raise UnsafeArchiveError(f"Part {n} is larger than declared")
            parts[n] = blob
            order.append(n)
        if require_ct and CT_PART not in parts:
            raise CorruptFileError(f"{name} is not an Open XML package ([Content_Types].xml missing)")
        return cls(parts, order)

    # ---- access -------------------------------------------------------
    def get(self, name: str) -> bytes | None:
        key = self._lower.get(name.lower())
        return self.parts.get(key) if key else None

    def has(self, name: str) -> bool:
        return name.lower() in self._lower

    def actual_name(self, name: str) -> str | None:
        return self._lower.get(name.lower())

    @staticmethod
    def rels_path(part: str) -> str:
        if part in ("", "/"):
            return "_rels/.rels"
        d, b = posixpath.split(part)
        return posixpath.join(d, "_rels", b + ".rels")

    @staticmethod
    def resolve(source_part: str, target: str) -> str:
        if target.startswith("/"):
            res = posixpath.normpath(target.lstrip("/"))
        else:
            base = posixpath.dirname(source_part) if source_part else ""
            res = posixpath.normpath(posixpath.join(base, target))
        # RFC 3986 dot-segment removal: ".." never climbs above the package root
        # (LibreOffice writes e.g. "../customXml/item1.xml" from the root).  Parts
        # are looked up in memory only, so clamping cannot reach the file system.
        while res.startswith("../"):
            res = res[3:]
        if res in ("..", ".", "") or "\x00" in res:
            raise UnsafeArchiveError(f"Invalid relationship target: {target!r}")
        return res

    @staticmethod
    def relative(source_part: str, target_part: str) -> str:
        base = posixpath.dirname(source_part) or "."
        return posixpath.relpath(target_part, base)

    def rels(self, part: str) -> list[Rel]:
        data = self.get(self.rels_path(part))
        return parse_rels(data, self.rels_path(part)) if data else []

    def content_types(self) -> tuple[dict[str, str], dict[str, str]]:
        return parse_content_types(self.parts[CT_PART])

    def content_type(self, part: str) -> str | None:
        defaults, overrides = self.content_types()
        ct = overrides.get("/" + part.lstrip("/").lower())
        if ct:
            return ct
        return defaults.get(part_ext(part))

    def main_part(self) -> str:
        for r in self.rels(""):
            if r.type == REL_OFFICE_DOC or r.type.endswith("/officeDocument"):
                return self.resolve("", r.target)
        raise CorruptFileError("Package has no main document relationship")

    def to_bytes(self) -> bytes:
        return write_package(self.parts, self.order)


def parse_rels(data: bytes, part: str = "") -> list[Rel]:
    root = parse_xml(data, part)
    out = []
    for el in root:
        if local(el.tag) == "Relationship":
            out.append(Rel(el.get("Id", ""), el.get("Type", ""), el.get("Target", ""),
                           el.get("TargetMode", "Internal")))
    return out


def build_rels(rels: list[Rel]) -> bytes:
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
             f'<Relationships xmlns="{NS_PKG_REL}">']
    for r in rels:
        mode = f' TargetMode="{r.mode}"' if r.mode and r.mode != "Internal" else ""
        lines.append(f'<Relationship Id="{escape_attr(r.id)}" Type="{escape_attr(r.type)}" '
                     f'Target="{escape_attr(r.target)}"{mode}/>')
    lines.append("</Relationships>")
    return "".join(lines).encode("utf-8")


def parse_content_types(data: bytes) -> tuple[dict[str, str], dict[str, str]]:
    root = parse_xml(data, CT_PART)
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for el in root:
        ln = local(el.tag)
        if ln == "Default":
            defaults[el.get("Extension", "").lower()] = el.get("ContentType", "")
        elif ln == "Override":
            overrides[el.get("PartName", "").lower()] = el.get("ContentType", "")
    return defaults, overrides


def build_content_types(defaults: dict[str, str], overrides: list[tuple[str, str]]) -> bytes:
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n',
             f'<Types xmlns="{NS_CT}">']
    for ext, ct in defaults.items():
        lines.append(f'<Default Extension="{escape_attr(ext)}" ContentType="{escape_attr(ct)}"/>')
    for pn, ct in overrides:
        lines.append(f'<Override PartName="{escape_attr(pn)}" ContentType="{escape_attr(ct)}"/>')
    lines.append("</Types>")
    return "".join(lines).encode("utf-8")


def write_package(parts: dict[str, bytes], order: list[str] | None = None) -> bytes:
    names = [n for n in (order or []) if n in parts]
    names += [n for n in parts if n not in set(names)]
    # [Content_Types].xml first, as Office does
    names.sort(key=lambda n: 0 if n == CT_PART else 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in names:
            check_part_name(n)
            info = zipfile.ZipInfo(n, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, parts[n])
    return buf.getvalue()
