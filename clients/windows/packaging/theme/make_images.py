"""Draw the images of the setup .exe's dark theme (FreefallDark.xml).

Run by hand after changing a colour or a size, then commit the PNGs:

    python clients/windows/packaging/theme/make_images.py

Needs Pillow. The colours match the macOS app's dark mode. Each image is
drawn on the window background, so rounded corners blend in wherever the
theme engine draws it. Buttons are twice their size in the theme
(FreefallDark.xml) and the engine scales them down, so they stay sharp at
150 and 200 % display scaling.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]

BACKGROUND = "#15171c"
SURFACE = "#27292f"
SURFACE_HOVER = "#30333a"
SURFACE_PRESSED = "#1d1f25"
BORDER = "#383b43"
ACCENT = "#fd6f43"
ACCENT_HOVER = "#ff8159"
ACCENT_PRESSED = "#e85f35"
ACCENT_RING = "#ffb39b"

SCALE = 2
BUTTON = (88 * SCALE, 30 * SCALE)
RADIUS = 6 * SCALE
SUPERSAMPLE = 4  # anti-aliased corners: draw big, then shrink


def rounded(size: tuple[int, int], fill: str, outline: str | None = None, ring: int = 0) -> Image.Image:
    w, h = size[0] * SUPERSAMPLE, size[1] * SUPERSAMPLE
    im = Image.new("RGB", (w, h), BACKGROUND)
    d = ImageDraw.Draw(im)
    r = RADIUS * SUPERSAMPLE
    if outline:
        d.rounded_rectangle((0, 0, w - 1, h - 1), r, fill=outline)
        inset = max(1, ring) * SUPERSAMPLE
        d.rounded_rectangle((inset, inset, w - 1 - inset, h - 1 - inset), max(0, r - inset), fill=fill)
    else:
        d.rounded_rectangle((0, 0, w - 1, h - 1), r, fill=fill)
    return im.resize(size, Image.Resampling.LANCZOS)


def buttons() -> dict[str, Image.Image]:
    return {
        "button.png": rounded(BUTTON, SURFACE, BORDER, 1),
        "button-hover.png": rounded(BUTTON, SURFACE_HOVER, BORDER, 1),
        "button-pressed.png": rounded(BUTTON, SURFACE_PRESSED, BORDER, 1),
        "button-focus.png": rounded(BUTTON, SURFACE, ACCENT, 2),
        "primary.png": rounded(BUTTON, ACCENT),
        "primary-hover.png": rounded(BUTTON, ACCENT_HOVER),
        "primary-pressed.png": rounded(BUTTON, ACCENT_PRESSED),
        "primary-focus.png": rounded(BUTTON, ACCENT, ACCENT_RING, 2),
    }


def progress() -> Image.Image:
    # The theme engine reads four 1-pixel columns: left edge, filled, empty, right edge.
    im = Image.new("RGB", (4, 6), SURFACE)
    ImageDraw.Draw(im).line((1, 0, 1, 5), fill=ACCENT)
    return im


def divider() -> Image.Image:
    return Image.new("RGB", (1, 1), SURFACE)


def logo() -> Image.Image:
    # The drop from the README logo, on the window background.
    art = Image.open(ROOT / "assets" / "freefall-logo-dark.png").convert("RGBA")
    drop = art.crop((0, 0, art.height, art.height))
    drop = drop.crop(drop.getbbox())
    side = max(drop.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(drop, ((side - drop.width) // 2, (side - drop.height) // 2), drop)
    out = Image.new("RGBA", (side, side), BACKGROUND)
    out.alpha_composite(square)
    return out.convert("RGB").resize((40 * SCALE, 40 * SCALE), Image.Resampling.LANCZOS)


def main() -> None:
    images = {**buttons(), "progress.png": progress(), "divider.png": divider(), "logo.png": logo()}
    for name, im in images.items():
        im.save(HERE / name, optimize=True)
        print(f"wrote {name} {im.size[0]}x{im.size[1]}")


if __name__ == "__main__":
    main()
