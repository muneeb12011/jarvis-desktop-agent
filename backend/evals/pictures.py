"""Makes the pictures the picture-reading tasks are shown (plain black text on white, like a scanned form)."""

from __future__ import annotations

import base64
import io


def render(lines: tuple[str, ...]) -> str:
    """A JPEG of the given lines of text, as base64. Needs Pillow, which Jarvis already installs."""
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.load_default(size=44)
    except TypeError:  # older Pillow: a small built-in font
        font = ImageFont.load_default()
    img = Image.new("RGB", (1100, 90 * len(lines) + 50), "white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((40, 30 + i * 90), line, fill="black", font=font)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode()
