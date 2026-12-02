"""Draw the BinaryGit icon (same mark as the GUI favicon: "01" on a blue
rounded square) as a multi-size Windows .ico.

    python tools/make_icon.py [out.ico]       # default: packaging/binarygit.ico
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BLUE = (37, 99, 235, 255)
SIZES = [16, 24, 32, 48, 64, 128, 256]


def _font(px: int):
    for name in ("consolab.ttf", "consola.ttf", "DejaVuSansMono-Bold.ttf", "Menlo.ttc", "cour.ttf"):
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default()


def draw(size: int) -> Image.Image:
    scale = 4                                  # draw large, then downsample for smooth edges
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 6 / 32), fill=BLUE)
    font = _font(int(s * 0.56))
    box = d.textbbox((0, 0), "01", font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((s - w) / 2 - box[0], (s - h) / 2 - box[1]), "01", font=font, fill="white")
    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "packaging" / "binarygit.ico"
    out.parent.mkdir(parents=True, exist_ok=True)
    big = draw(256)
    big.save(out, format="ICO", sizes=[(n, n) for n in SIZES], append_images=[draw(n) for n in SIZES[:-1]])
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
