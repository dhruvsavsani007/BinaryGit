"""Fallback plugin for formats without structural support.  Never merges
content: a merge only succeeds when one side is unchanged."""

from __future__ import annotations

import hashlib

from binarygit.core.model import (CAT_MODIFIED, CHOICE_OURS, CHOICE_THEIRS, Change, Conflict, FileDiff, MergeNote,
                                  MergeSession, ValidationReport)
from binarygit.core.plugin import Capabilities, FormatPlugin


def _h(b: bytes | None) -> str | None:
    return hashlib.sha1(b).hexdigest() if b is not None else None


class OpaqueMergeSession(MergeSession):
    format = "binary"

    def __init__(self, base, ours, theirs, path):
        super().__init__(path)
        self.ours, self.theirs = ours, theirs
        self.choice = None
        hb, ho, ht = _h(base), _h(ours), _h(theirs)
        if ho == ht or ht == hb:
            self.choice = "ours"
        elif ho == hb:
            self.choice = "theirs"
            self.notes.append(MergeNote("theirs", "Took theirs' version (ours unchanged)"))
        else:
            c = Conflict(category="binary", description="Binary file changed on both branches; contents cannot be merged",
                         base=f"sha1 {hb[:10]}" if hb else None, ours=f"sha1 {ho[:10]}", theirs=f"sha1 {ht[:10]}",
                         options=[CHOICE_OURS, CHOICE_THEIRS])
            c.apply = lambda ch, mv: setattr(self, "choice", ch)
            self.conflicts.append(c)

    def build_output(self, allow_unresolved=False) -> bytes:
        ch = self.whole_file_choice or self.choice or ("ours" if allow_unresolved else None)
        if ch is None:
            raise ValueError("unresolved conflict")
        return self.ours if ch == "ours" else self.theirs

    def validate(self, data: bytes) -> ValidationReport:
        return ValidationReport(ok=True, checks=["Binary content taken verbatim from one side"])


class OpaquePlugin(FormatPlugin):
    name = "opaque"
    label = "Binary (opaque)"
    extensions = ()
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="generic")
    priority = -100

    def detect(self, data, path):
        return True

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        fd = FileDiff(path=path, format="binary", old_label=old_label, new_label=new_label)
        if _h(old) != _h(new):
            fd.add(Change("content_changed", CAT_MODIFIED, "file", None, None,
                          {"size": len(old) if old is not None else None, "sha1": _h(old)},
                          {"size": len(new) if new is not None else None, "sha1": _h(new)}, {},
                          "Binary content changed"))
        fd.identical = not fd.changes
        fd.view = {"kind": "generic"}
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        return OpaqueMergeSession(base, ours, theirs, path)

    def textconv(self, data: bytes, path: str = "") -> str:
        return f"binary file: {len(data)} bytes, sha1 {_h(data)}\n"
