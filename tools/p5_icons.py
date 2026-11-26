"""Generate the PWA icons from project colours and simple geometry."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "icons"
SCALE = 4
SIZE = 512


def rounded_mask(size, radius):
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def build(rounded=True):
    s = SIZE * SCALE
    # Full-bleed deep-navy tile with a soft mint glow (maskable-safe: art inside 80%).
    bg = Image.new("RGB", (s, s), "#0b1220")
    glow = Image.new("RGB", (s, s), "#0b1220")
    gd = ImageDraw.Draw(glow)
    for i in range(28, 0, -1):
        r = int(s * (0.20 + i * 0.018))
        alpha = int(4 + i * 1.6)
        gd.ellipse((s * 0.5 - r, s * 0.42 - r, s * 0.5 + r, s * 0.42 + r), fill=(16, 50 + alpha, 38 + alpha))
    bg = Image.blend(bg, glow, 0.85).filter(ImageFilter.GaussianBlur(s * 0.02))

    d = ImageDraw.Draw(bg)
    mint, cyan, red, leaf = "#3ddc97", "#4cc9f0", "#ff5d73", "#2fbf78"
    line = max(6, int(s * 0.028))

    # Ground line and greenhouse arch (the project's 72x56 m round-arch house).
    d.line((s * 0.20, s * 0.76, s * 0.80, s * 0.76), fill=cyan, width=max(4, int(s * 0.012)))
    left, right, base_y, top_y = s * 0.24, s * 0.76, s * 0.76, s * 0.36
    d.line((left, base_y, left, top_y), fill=mint, width=line)
    d.line((right, base_y, right, top_y), fill=mint, width=line)
    d.arc((left, top_y - (right - left) / 2, right, top_y + (right - left) / 2), 180, 360, fill=mint, width=line)
    # Side posts / crop rows.
    for frac in (0.38, 0.50, 0.62):
        d.line((s * frac, s * 0.46, s * frac, s * 0.72), fill=(61, 220, 151, 90), width=max(3, int(s * 0.008)))

    # Strawberry: rounded body + points, leaves on top.
    cx, cy, rw, rh = s * 0.5, s * 0.585, s * 0.135, s * 0.155
    body = [
        (cx, cy + rh),
        (cx - rw * 1.15, cy + rh * 0.18),
        (cx - rw, cy - rh * 0.55),
        (cx - rw * 0.45, cy - rh * 0.72),
        (cx + rw * 0.45, cy - rh * 0.72),
        (cx + rw, cy - rh * 0.55),
        (cx + rw * 1.15, cy + rh * 0.18),
    ]
    d.polygon(body, fill=red)
    d.ellipse((cx - rw, cy - rh * 0.80, cx + rw, cy + rh * 0.45), fill=red)
    # Seeds.
    for dx, dy in ((-0.45, -0.15), (0.42, -0.05), (-0.18, 0.35), (0.20, 0.48), (0.0, 0.05), (-0.55, 0.35), (0.58, 0.32)):
        rr = max(2, int(s * 0.008))
        px, py = cx + dx * rw, cy + dy * rh
        d.ellipse((px - rr, py - rr, px + rr, py + rr), fill="#ffd7a3")
    # Leaves.
    leaf_pts = [
        (cx - rw * 0.95, cy - rh * 0.78),
        (cx - rw * 0.35, cy - rh * 0.98),
        (cx, cy - rh * 0.74),
        (cx + rw * 0.35, cy - rh * 0.98),
        (cx + rw * 0.95, cy - rh * 0.78),
        (cx, cy - rh * 0.50),
    ]
    d.polygon(leaf_pts, fill=leaf)
    d.line((cx, cy - rh * 0.95, cx, cy - rh * 0.45), fill="#1d8f59", width=max(3, int(s * 0.007)))

    icon = bg.resize((SIZE, SIZE), Image.LANCZOS)
    if rounded:
        icon.putalpha(rounded_mask(SIZE, int(SIZE * 0.22)))
    return icon


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    icon = build()
    for size in (192, 512):
        icon.resize((size, size), Image.LANCZOS).save(OUT / ("icon-%d.png" % size))
    # Maskable: full-bleed square, art stays inside the central safe zone.
    build(rounded=False).save(OUT / "icon-maskable-512.png")
    print("icons ->", OUT)


if __name__ == "__main__":
    main()