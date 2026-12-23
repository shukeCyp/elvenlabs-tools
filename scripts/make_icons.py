"""Generate clean vector-style PNG, ICO (Windows), and ICNS (macOS) app icons."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw


def draw_icon(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.08)
    radius = int(size * 0.22)
    # Linear-inspired deep obsidian-indigo rounded squircle background
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(18, 21, 28, 255),
        outline=(94, 106, 210, 230),
        width=max(2, int(size * 0.018)),
    )

    # Subtle inner indigo glow band
    inner = int(size * 0.14)
    draw.rounded_rectangle(
        [inner, inner, size - inner, size - inner],
        radius=int(size * 0.17),
        fill=(94, 106, 210, 255),
    )

    # 4 crisp audio waveform bars
    bars = [
        (0.28, 0.36, 0.64, 215),
        (0.42, 0.25, 0.75, 255),
        (0.56, 0.20, 0.80, 255),
        (0.70, 0.33, 0.67, 225),
    ]
    bar_w = size * 0.085
    for cx_ratio, y0_ratio, y1_ratio, alpha in bars:
        x0 = int(size * cx_ratio - bar_w / 2)
        x1 = int(size * cx_ratio + bar_w / 2)
        y0 = int(size * y0_ratio)
        y1 = int(size * y1_ratio)
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=int(bar_w / 2),
            fill=(255, 255, 255, alpha),
        )
    return img


def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "build/icons")
    out_dir.mkdir(parents=True, exist_ok=True)
    master = draw_icon(1024)
    png_path = out_dir / "icon.png"
    master.save(png_path, format="PNG")

    ico_path = out_dir / "icon.ico"
    master.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {png_path} and {ico_path}")

    if sys.platform == "darwin":
        iconset = out_dir / "ElvenLabsTools.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        for sz in (16, 32, 128, 256, 512):
            master.resize((sz, sz), Image.Resampling.LANCZOS).save(iconset / f"icon_{sz}x{sz}.png")
            master.resize((sz * 2, sz * 2), Image.Resampling.LANCZOS).save(
                iconset / f"icon_{sz}x{sz}@2x.png"
            )
        icns_path = out_dir / "icon.icns"
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
        print(f"Generated {icns_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
