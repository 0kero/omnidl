"""Generate crisp supersampled multi-resolution Windows .ico and .png icons for OmniDL."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def _lerp(a: int, b: int, t: float) -> int:
    return int(a + (b - a) * t)


def generate_icons(assets_dir: Path) -> tuple[Path, Path]:
    assets_dir.mkdir(parents=True, exist_ok=True)
    # Render at 2x (1024x1024) and downsample with LANCZOS for razor-sharp anti-aliasing
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # Diagonal gradient background (deep midnight navy -> royal blue -> electric cyan)
    grad = Image.new("RGBA", (size, size))
    grad_px = grad.load()
    c1 = (15, 23, 42)     # #0F172A
    c2 = (37, 99, 235)    # #2563EB
    c3 = (6, 182, 212)    # #06B6D4
    for y in range(size):
        for x in range(size):
            t = (x * 0.42 + y * 0.58) / size
            if t < 0.55:
                k = t / 0.55
                r = _lerp(c1[0], c2[0], k)
                g = _lerp(c1[1], c2[1], k)
                b = _lerp(c1[2], c2[2], k)
            else:
                k = (t - 0.55) / 0.45
                r = _lerp(c2[0], c3[0], k)
                g = _lerp(c2[1], c3[1], k)
                b = _lerp(c2[2], c3[2], k)
            grad_px[x, y] = (r, g, b, 255)

    # Rounded squircle mask
    mask = Image.new("L", (size, size), 0)
    mask_draw = ImageDraw.Draw(mask)
    pad = 56
    radius = 224
    mask_draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=255,
    )
    img.paste(grad, (0, 0), mask)

    # Composite translucent elements cleanly with alpha_composite
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    # Subtle inner border highlight
    odraw.rounded_rectangle(
        [pad + 12, pad + 12, size - pad - 12, size - pad - 12],
        radius=radius - 12,
        outline=(255, 255, 255, 60),
        width=12,
    )

    # Soft translucent circular backdrop centered around the entire download emblem
    cx, cy = size // 2, size // 2
    circle_r = 324
    odraw.ellipse(
        [cx - circle_r, cy - circle_r, cx + circle_r, cy + circle_r],
        fill=(15, 23, 42, 65),
        outline=(255, 255, 255, 90),
        width=14,
    )
    img = Image.alpha_composite(img, overlay)

    draw = ImageDraw.Draw(img)
    white = (248, 250, 252, 255)
    cyan = (103, 232, 249, 255)

    # Download arrow cleanly centered inside circle with generous padding above tray
    stem_w = 96
    draw.rounded_rectangle(
        [cx - stem_w // 2, cy - 210, cx + stem_w // 2, cy + 16],
        radius=36,
        fill=white,
    )
    draw.polygon(
        [
            (cx - 170, cy - 18),
            (cx + 170, cy - 18),
            (cx, cy + 148),
        ],
        fill=white,
    )

    # Clean tray bar inside the lower portion of the circle, no overlap
    tray_y = cy + 178
    draw.rounded_rectangle(
        [cx - 176, tray_y, cx + 176, tray_y + 46],
        radius=23,
        fill=cyan,
    )

    final_512 = img.resize((512, 512), Image.Resampling.LANCZOS)
    png_path = assets_dir / "omnidl.png"
    ico_path = assets_dir / "omnidl.ico"
    final_512.save(png_path, format="PNG")
    final_512.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, png_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    ico, png = generate_icons(root / "assets")
    print(f"Generated: {ico} and {png}")
