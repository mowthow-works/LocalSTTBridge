#!/usr/bin/env python3
"""Generate a multi-size Windows .ico file for LocalSTTBridge."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def main() -> None:
    out_path = Path(__file__).resolve().parent / "app.ico"
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Teal-green circular badge
    draw.ellipse((16, 16, 240, 240), fill=(34, 197, 94, 255), outline=(255, 255, 255, 240), width=12)
    # Microphone glyph
    draw.rounded_rectangle((96, 56, 160, 144), radius=32, fill=(255, 255, 255, 255))
    draw.arc((72, 88, 184, 176), start=0, end=180, fill=(255, 255, 255, 255), width=12)
    draw.line((128, 176, 128, 204), fill=(255, 255, 255, 255), width=12)
    draw.line((96, 204, 160, 204), fill=(255, 255, 255, 255), width=12)

    img.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {out_path}")


if __name__ == "__main__":
    main()
