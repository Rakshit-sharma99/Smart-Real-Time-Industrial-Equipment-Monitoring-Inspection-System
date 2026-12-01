"""
Generate the PWA icons (static/icons/icon-192.png and icon-512.png) with Pillow.

    python scripts/make_icons.py

The icon is the app's logo (templates/partials/logo.html): a plate seen from above whose centre is a
camera lens, a lime lens on a black tile. Run once; the PNGs are committed.
"""
from pathlib import Path

from PIL import Image, ImageDraw

TILE = (14, 15, 17)             # #0e0f11
LIME = (196, 242, 42)          # #c4f22a
INK = (14, 15, 17)
WHITE = (255, 255, 255)
OUT_DIR = Path(__file__).resolve().parent.parent / "static" / "icons"


def make_icon(size):
    scale = 4  # draw large, then shrink for smooth edges
    big = size * scale
    # Full-bleed square, so the icon also works as a "maskable" icon (safe zone = centre 80 %).
    image = Image.new("RGBA", (big, big), TILE + (255,))
    draw = ImageDraw.Draw(image)
    c = big / 2
    ring, ring_w = big * 0.30, big * 0.055
    draw.ellipse([c - ring, c - ring, c + ring, c + ring], outline=WHITE, width=round(ring_w))
    inner = big * 0.205
    draw.ellipse([c - inner, c - inner, c + inner, c + inner], outline=(255, 255, 255, 110), width=round(big * 0.02))
    lens = big * 0.14
    draw.ellipse([c - lens, c - lens, c + lens, c + lens], fill=LIME)
    pupil = big * 0.0625
    draw.ellipse([c - pupil, c - pupil, c + pupil, c + pupil], fill=INK)
    glint, gx, gy = big * 0.03, c + big * 0.055, c - big * 0.055
    draw.ellipse([gx - glint, gy - glint, gx + glint, gy + glint], fill=WHITE)
    return image.resize((size, size), Image.LANCZOS)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        path = OUT_DIR / f"icon-{size}.png"
        make_icon(size).save(path, optimize=True)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
