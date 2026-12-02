"""Plugin registry: built-in plugins plus third-party plugins discovered via
the ``binarygit.plugins`` entry-point group."""

from __future__ import annotations

import logging
from importlib.metadata import entry_points

from binarygit.core.errors import UnsupportedFormatError
from binarygit.core.plugin import FormatPlugin

log = logging.getLogger(__name__)

_registry: list[FormatPlugin] | None = None


def _builtin() -> list[FormatPlugin]:
    from binarygit.formats.excel.plugin import ExcelPlugin
    from binarygit.formats.legacy_excel import XlsPlugin, XlsbPlugin
    from binarygit.formats.csv_plugin import CsvPlugin
    from binarygit.formats.opaque import OpaquePlugin
    from binarygit.formats.json_plugin import JsonPlugin
    from binarygit.formats.xml_plugin import XmlPlugin
    from binarygit.formats.ooxml.word import WordPlugin
    from binarygit.formats.ooxml.powerpoint import PowerPointPlugin
    from binarygit.formats.sqlite_plugin import SqlitePlugin
    from binarygit.formats.parquet_plugin import ParquetPlugin
    from binarygit.formats.yamltoml import TomlPlugin, YamlPlugin
    from binarygit.formats.odf import OdfPlugin
    from binarygit.formats.image_plugin import ImagePlugin
    return [ExcelPlugin(), XlsPlugin(), XlsbPlugin(), CsvPlugin(), WordPlugin(), PowerPointPlugin(), OdfPlugin(),
            SqlitePlugin(), ParquetPlugin(), JsonPlugin(), YamlPlugin(), TomlPlugin(), XmlPlugin(), ImagePlugin(),
            OpaquePlugin()]


def plugins() -> list[FormatPlugin]:
    global _registry
    if _registry is None:
        found = _builtin()
        try:
            for ep in entry_points(group="binarygit.plugins"):
                try:
                    cls = ep.load()
                    found.append(cls() if isinstance(cls, type) else cls)
                except Exception as exc:  # never let a broken plugin break the tool
                    log.warning("Failed to load plugin %s: %s", ep.name, exc)
        except Exception:  # pragma: no cover
            pass
        _registry = sorted(found, key=lambda p: -p.priority)
    return _registry


def register(plugin: FormatPlugin) -> None:
    lst = plugins()
    lst.append(plugin)
    lst.sort(key=lambda p: -p.priority)


def find_plugin(path: str, data: bytes | None = None, allow_fallback: bool = True) -> FormatPlugin:
    for p in plugins():
        if p.name == "opaque":
            continue
        try:
            if p.detect(data, path):
                return p
        except Exception:
            continue
    if allow_fallback:
        return get_plugin("opaque")
    raise UnsupportedFormatError(f"No plugin supports {path!r}")


def get_plugin(name: str) -> FormatPlugin:
    for p in plugins():
        if p.name == name:
            return p
    raise UnsupportedFormatError(f"Unknown plugin {name!r}")


def is_supported(path: str) -> bool:
    """True if a non-fallback plugin claims this path by extension."""
    low = path.lower()
    return any(p.name != "opaque" and low.endswith(p.extensions) for p in plugins())
