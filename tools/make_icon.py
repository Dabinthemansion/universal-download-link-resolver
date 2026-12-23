"""Generate assets/app.ico with Pillow (developer tool, not bundled in the app).

The icon is the Relay mark from the app shell: a graphite instrument plate,
a warm-white input route, a cyan source node and an ember download arrow.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

TILE = (27, 34, 43, 255)
TILE_EDGE = (58, 69, 82, 255)
ROUTE = (242, 238, 230, 255)
ACCENT = (255, 107, 44, 255)
NODE = (86, 194, 211, 255)


def _chamfer_box(x: float, y: float, size: float, cut: float) -> list[tuple[float, float]]:
    """Rectangle with cut top-right and bottom-left corners."""
    x2, y2 = x + size, y + size
    return [
        (x, y),
        (x2 - cut, y),
        (x2, y + cut),
        (x2, y2),
        (x + cut, y2),
        (x, y2 - cut),
    ]


def _thick_line(
    draw: ImageDraw.ImageDraw,
    start: tuple[float, float],
    end: tuple[float, float],
    color: tuple[int, int, int, int],
    width: int,
) -> None:
    draw.line([start, end], fill=color, width=width)
    radius = width / 2
    for px, py in (start, end):
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill=color)


def make_icon(size: int = 1024) -> Image.Image:
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)

    margin = size * 0.055
    tile_size = size - margin * 2
    cut = tile_size * 0.17
    plate = _chamfer_box(margin, margin, tile_size, cut)
    draw.polygon(plate, fill=TILE)
    draw.line(plate + [plate[0]], fill=TILE_EDGE, width=max(4, round(size * 0.014)), joint="curve")

    x, y, s = margin, margin, tile_size
    stroke = max(8, round(s * 0.085))
    p0 = (x + s * 0.22, y + s * 0.30)
    p1 = (x + s * 0.48, y + s * 0.30)
    p2 = (x + s * 0.68, y + s * 0.54)
    p3 = (x + s * 0.68, y + s * 0.70)

    _thick_line(draw, p0, p1, ROUTE, stroke)
    _thick_line(draw, p1, p2, ACCENT, stroke)
    _thick_line(draw, p2, p3, ACCENT, stroke)

    # Input node.
    r = s * 0.092
    draw.ellipse((p0[0] - r, p0[1] - r, p0[0] + r, p0[1] + r), fill=NODE)

    # Output arrow head.
    head = s * 0.155
    tip = (p3[0], y + s * 0.865)
    draw.polygon(
        [
            (p3[0] - head, p3[1] - s * 0.035),
            (p3[0] + head, p3[1] - s * 0.035),
            tip,
        ],
        fill=ACCENT,
    )

    # Reference tick in the lower-left corner.
    tick_w = max(5, round(stroke * 0.55))
    tick_a = (x + s * 0.20, y + s * 0.72)
    tick_b = (x + s * 0.20, y + s * 0.80)
    tick_c = (x + s * 0.34, y + s * 0.80)
    _thick_line(draw, tick_a, tick_b, ROUTE, tick_w)
    _thick_line(draw, tick_b, tick_c, ROUTE, tick_w)

    return icon


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    icon = make_icon(1024)
    preview = ASSETS.parent / "build" / "icon-preview.png"
    preview.parent.mkdir(parents=True, exist_ok=True)
    icon.resize((256, 256), Image.Resampling.LANCZOS).save(preview)
    icon.save(
        ASSETS / "app.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Wrote {ASSETS / 'app.ico'} ({len(icon.tobytes())} bytes raw)")


if __name__ == "__main__":
    main()
