"""Render demo.gif from the real output of `jig --demo`. Development only; needs Pillow."""

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[2]
COLORS = {"FAIL": "#ff7b72", "pass": "#42c7a0", "1/2 ": "#73aaff", "2/2 ": "#73aaff"}


def main() -> None:
    out = subprocess.run([sys.executable, "-B", str(REPO / "jig.py"), "--demo"], capture_output=True, text=True, check=True).stdout
    lines = ["$ jig --demo", *out.rstrip().splitlines()]
    font = ImageFont.truetype(sys.argv[1] if len(sys.argv) > 1 else "DejaVuSansMono.ttf", 17)
    size = int(max(font.getlength(line) for line in lines)) + 48, len(lines) * 25 + 40

    def frame(count: int) -> Image.Image:
        image = Image.new("RGB", size, "#0f1420")
        draw = ImageDraw.Draw(image)
        for i, line in enumerate(lines[:count]):
            draw.text((24, 20 + i * 25), line, font=font, fill=COLORS.get(line[:4], "#d7deea"))
        return image.quantize(128)

    second = next(i for i, line in enumerate(lines) if line.startswith("2/2"))
    end = next(i for i, line in enumerate(lines) if line.startswith("The check"))
    steps = [(1, 900), (second - 1, 3500), (end - 1, 2500), (len(lines), 6000)]
    first, *rest = (frame(count) for count, _ in steps)
    first.save(REPO / "docs/assets/demo.gif", save_all=True, append_images=rest, duration=[ms for _, ms in steps], loop=0, optimize=True)


if __name__ == "__main__":
    main()
