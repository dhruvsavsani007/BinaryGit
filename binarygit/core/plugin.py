"""Plugin contract.  Each binary format is handled by an independent plugin that
knows nothing about Git; the Git layer hands it raw bytes."""

from __future__ import annotations

from dataclasses import dataclass

from binarygit.core.model import FileDiff, MergeSession


@dataclass(frozen=True)
class Capabilities:
    diff: bool = True
    merge: bool = False         # can it perform a semantic three-way merge?
    textconv: bool = True
    visual: str = "generic"     # viewer kind the UI should use: "grid" | "generic"


class FormatPlugin:
    name: str = "base"
    label: str = "Base"
    extensions: tuple[str, ...] = ()
    capabilities = Capabilities()
    priority: int = 0           # higher wins when several plugins match

    def detect(self, data: bytes | None, path: str) -> bool:
        """Return True if this plugin can handle the file.  ``data`` may be
        None when only the path is known (e.g. listing changed files)."""
        return path.lower().endswith(self.extensions)

    def diff(self, old: bytes | None, new: bytes | None, path: str = "",
             old_label: str = "old", new_label: str = "new", options: dict | None = None) -> FileDiff:
        raise NotImplementedError

    def merge(self, base: bytes | None, ours: bytes, theirs: bytes, path: str = "",
              options: dict | None = None) -> MergeSession:
        raise NotImplementedError

    def textconv(self, data: bytes, path: str = "") -> str:
        raise NotImplementedError

    def info(self) -> dict:
        return {"name": self.name, "label": self.label, "extensions": list(self.extensions),
                "diff": self.capabilities.diff, "merge": self.capabilities.merge,
                "textconv": self.capabilities.textconv, "visual": self.capabilities.visual}
