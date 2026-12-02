"""Images (.png, .jpg, .gif, .bmp, .webp, .tif): a visual diff.

Needs the optional Pillow package (``pip install binarygit[image]``); without
it images are compared by size and hash like any binary file.  The diff
reports size, format and colour-mode changes and which pixels changed (count
and bounding box), and the GUI shows before / after / changed pixels.
Images are never merged pixel by pixel: a merge takes the side that changed,
or asks which version to keep.
"""

from __future__ import annotations

import base64
import io

from binarygit.core.errors import CorruptFileError
from binarygit.core.model import CAT_ADDED, CAT_DELETED, CAT_FORMAT, CAT_METADATA, CAT_MODIFIED, Change, FileDiff, MergeSession
from binarygit.core.plugin import Capabilities, FormatPlugin
from binarygit.formats.opaque import OpaqueMergeSession, OpaquePlugin

PREVIEW = 1024                    # longest side of the images sent to the GUI
MAX_PIXELS = 50_000_000
SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*")


def have_pillow() -> bool:
    try:
        import PIL.Image  # noqa: F401
        return True
    except ImportError:
        return False


def load(data: bytes):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS              # refuse decompression bombs
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types
        raise CorruptFileError(f"not a readable image: {exc}") from exc
    return im


def _preview(im) -> str:
    from PIL import Image
    p = im.convert("RGBA")
    p.thumbnail((PREVIEW, PREVIEW), Image.LANCZOS)
    buf = io.BytesIO()
    p.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def pixel_diff(a, b) -> dict:
    """Changed pixels of two same-size images: count, bounding box and a
    highlight image (changed pixels red over a faded copy of the new image)."""
    from PIL import Image, ImageChops
    ra, rb = a.convert("RGBA"), b.convert("RGBA")
    diff = ImageChops.difference(ra, rb)
    mask = diff.convert("L").point(lambda v: 255 if v > 0 else 0)
    box = mask.getbbox()
    changed = sum(mask.histogram()[255:]) if box else 0
    faded = Image.blend(Image.new("RGBA", rb.size, (255, 255, 255, 255)), rb, 0.35)
    red = Image.new("RGBA", rb.size, (230, 30, 30, 255))
    faded.paste(red, (0, 0), mask)
    return {"changed": changed, "box": box, "highlight": _preview(faded)}


class ImagePlugin(FormatPlugin):
    name = "image"
    label = "Image"
    extensions = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff")
    capabilities = Capabilities(diff=True, merge=True, textconv=True, visual="image")
    priority = 30

    def detect(self, data, path):
        if path.lower().endswith(self.extensions):
            return True
        return bool(data) and (data.startswith(SIGNATURES) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"))

    def diff(self, old, new, path="", old_label="old", new_label="new", options=None) -> FileDiff:
        if not have_pillow():
            fd = OpaquePlugin().diff(old, new, path, old_label, new_label)
            fd.format = "image"
            fd.warnings.append("Install Pillow to compare images visually (pip install binarygit[image])")
            return fd
        fd = FileDiff(path=path, format="image", old_label=old_label, new_label=new_label)
        a = load(old) if old is not None else None
        b = load(new) if new is not None else None
        view: dict = {"kind": "image", "old": None, "new": None, "highlight": None}
        for key, im in (("old", a), ("new", b)):
            if im is not None:
                view[key] = {"src": _preview(im), "width": im.width, "height": im.height, "format": im.format,
                             "mode": im.mode, "frames": getattr(im, "n_frames", 1)}
        if a is None or b is None:
            fd.add(Change("file_added" if a is None else "file_deleted", CAT_ADDED if a is None else CAT_DELETED, "file",
                          None, None, None, None, {}, "Image added" if a is None else "Image deleted"))
        else:
            if a.size != b.size:
                fd.add(Change("image_resized", CAT_MODIFIED, "image", None, None, f"{a.width}×{a.height}",
                              f"{b.width}×{b.height}", {}, f"Size {a.width}×{a.height} → {b.width}×{b.height}"))
            if a.format != b.format:
                fd.add(Change("image_format", CAT_METADATA, "image", None, None, a.format, b.format, {},
                              f"File format {a.format} → {b.format}"))
            if a.mode != b.mode:
                fd.add(Change("image_mode", CAT_FORMAT, "image", None, None, a.mode, b.mode, {},
                              f"Colour mode {a.mode} → {b.mode}"))
            if a.size == b.size:
                d = pixel_diff(a, b)
                view["highlight"] = d["highlight"] if d["changed"] else None
                if d["changed"]:
                    x0, y0, x1, y1 = d["box"]
                    total = a.width * a.height
                    fd.add(Change("pixels_changed", CAT_MODIFIED, "image", None, f"{x0},{y0}–{x1 - 1},{y1 - 1}", None,
                                  d["changed"], {"box": [x0, y0, x1, y1]},
                                  f"{d['changed']:,} pixel(s) changed ({100 * d['changed'] / total:.2f}%) in the area "
                                  f"x {x0}–{x1 - 1}, y {y0}–{y1 - 1}"))
            if not fd.changes and old != new:
                fd.add(Change("image_bytes", CAT_METADATA, "image", None, None, len(old), len(new), {},
                              "Same pixels, different file (metadata or compression)"))
        fd.identical = not fd.changes
        fd.view = view
        return fd

    def merge(self, base, ours, theirs, path="", options=None) -> MergeSession:
        s = OpaqueMergeSession(base, ours, theirs, path)
        s.format = "image"
        if s.conflicts:
            s.conflicts[0].description = "Image changed on both branches; pixels cannot be merged - choose the version to keep"
        return s

    def textconv(self, data: bytes, path: str = "") -> str:
        if not have_pillow():
            return OpaquePlugin().textconv(data, path)
        im = load(data)
        return f"image: {im.format} {im.width}x{im.height} {im.mode}, {len(data)} bytes\n"
