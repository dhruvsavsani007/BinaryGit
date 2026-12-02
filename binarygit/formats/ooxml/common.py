"""Pieces shared by the Word and PowerPoint plugins."""

from __future__ import annotations

import fnmatch

from binarygit.core.model import CHOICE_OURS, CHOICE_THEIRS, MergeNote, MergeSession, ValidationReport
from binarygit.core.xmltree import XNode
from binarygit.formats.ooxml.opcmerge import OpcMerger
from binarygit.formats.treemerge import Profile

# parts that only describe the save (statistics, thumbnails, window positions)
AUTO_OURS = ["docProps/app.xml", "docProps/thumbnail.*", "ppt/viewProps.xml", "word/webSettings.xml"]


def auto_ours(name: str) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in AUTO_OURS)


class CoreProfile(Profile):
    """docProps/core.xml: save metadata is not worth a conflict."""
    SAVE_FIELDS = {"dcterms:modified", "cp:lastModifiedBy", "cp:revision", "dcterms:created"}

    def prefer_ours(self, n: XNode) -> bool:
        return n.tag in self.SAVE_FIELDS

    def kind_of(self, n: XNode) -> str:
        return "property"

    def describe(self, n: XNode | None):
        if n is None:
            return None
        return "".join(n.itertext()) if n.tag != "cp:coreProperties" else super().describe(n)


class OoxmlMergeSession(MergeSession):
    """Base for Word / PowerPoint sessions (an OpcMerger does the work)."""
    format = "ooxml"
    lo_suffix = ".docx"

    def __init__(self, base: bytes | None, ours: bytes, theirs: bytes, path: str, options: dict | None = None):
        super().__init__(path)
        self.ours_bytes, self.theirs_bytes = ours, theirs
        self.options = options or {}
        self.taken: bytes | None = None
        self.m: OpcMerger | None = None
        if ours == theirs or theirs == base:
            self.taken = ours
            return
        if base is not None and ours == base:
            self.taken = theirs
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
            return
        if not base:
            self.warnings.append("No common ancestor: parts present in both versions were merged as additions")
        self.m = self.make_merger(base, ours, theirs, path)

    def make_merger(self, base, ours, theirs, path) -> OpcMerger:  # pragma: no cover - abstract
        raise NotImplementedError

    def build_output(self, allow_unresolved: bool = False) -> bytes:
        if self.whole_file_choice == CHOICE_OURS:
            return self.ours_bytes
        if self.whole_file_choice == CHOICE_THEIRS:
            return self.theirs_bytes
        if self.taken is not None:
            return self.taken
        if self.unresolved and not allow_unresolved:
            raise ValueError("unresolved conflicts")
        return self.m.build()

    def validate(self, data: bytes) -> ValidationReport:
        if self.m is not None and self.whole_file_choice is None and self.taken is None:
            rep = self.m.validate(data)
        else:
            from binarygit.core.opc import Package
            rep = ValidationReport(ok=True)
            try:
                Package.from_bytes(data, self.path)
                rep.checks.append("Package opens")
            except Exception as exc:  # noqa: BLE001
                rep.ok = False
                rep.errors.append(str(exc))
        self.extra_checks(data, rep)
        self._libreoffice(data, rep)
        rep.ok = not rep.errors
        return rep

    def extra_checks(self, data: bytes, rep: ValidationReport) -> None:
        pass

    def _libreoffice(self, data: bytes, rep: ValidationReport) -> None:
        mode = self.options.get("libreoffice", "off")
        if mode == "off" or not rep.ok:
            return
        from binarygit.formats.excel.external import convert_with_libreoffice, find_soffice
        soffice = find_soffice(self.options.get("libreoffice_path") or None)
        if not soffice:
            (rep.errors if mode == "required" else rep.warnings).append(
                "LibreOffice not found: application-level check skipped")
            return
        try:
            pdf = convert_with_libreoffice(data, soffice, self.lo_suffix, target="pdf")
            if not pdf.startswith(b"%PDF"):
                raise RuntimeError("no PDF produced")
            rep.checks.append("Opened and rendered by LibreOffice")
        except Exception as exc:  # noqa: BLE001
            rep.errors.append(f"LibreOffice could not open the merged file: {exc}")
