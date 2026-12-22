"""Generate assets/app.ico with Pillow (developer tool, not bundled in the app)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def make_icon(size: int = 1024) -> Image.Image:
    # Vertical indigo-to-navy gradient clipped to a rounded square.
    top = (84, 100, 245)
    bottom = (28, 37, 96)
    gradient = Image.new("RGB", (1, size))
    for y in range(size):
        gradient.putpixel((0, y), lerp(top, bottom, y / max(1, size - 1)))
    gradient = gradient.resize((size, size))

    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    margin = round(size * 0.055)
    radius = round(size * 0.22)
    mask_draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin), radius=radius, fill=255
    )
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    icon.paste(gradient, (0, 0), mask)

    draw = ImageDraw.Draw(icon)
    white = (255, 255, 255, 255)
    soft = (213, 221, 255, 255)

    # Subtle highlight ring near the top for depth.
    draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin),
        radius=radius,
        outline=(255, 255, 255, 36),
        width=max(2, round(size * 0.012)),
    )

    # Download arrow: shaft + head.
    cx = size / 2
    shaft_w = size * 0.13
    shaft_top = size * 0.235
    shaft_bottom = size * 0.555
    draw.rounded_rectangle(
        (cx - shaft_w / 2, shaft_top, cx + shaft_w / 2, shaft_bottom),
        radius=shaft_w * 0.28,
        fill=white,
    )
    head_w = size * 0.34
    head_top = size * 0.50
    head_tip = size * 0.735
    draw.polygon(
        [(cx - head_w / 2, head_top), (cx + head_w / 2, head_top), (cx, head_tip)],
        fill=white,
    )

    # Tray line under the arrow.
    tray_w = size * 0.46
    tray_y = size * 0.805
    tray_h = size * 0.072
    draw.rounded_rectangle(
        (cx - tray_w / 2, tray_y, cx + tray_w / 2, tray_y + tray_h),
        radius=tray_h / 2,
        fill=soft,
    )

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
