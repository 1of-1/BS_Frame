#!/usr/bin/env python3
"""Redraws the boot-screen pictures in this folder. Only needed to change the design.

Needs `pip install cairocffi pillow` and the Poppins Bold font. Run it from anywhere.
boot-N.png is pre-rotated for ROTATE=N, because the boot screen can't rotate;
upright-*.png are for the desktop, which labwc rotates. blank-cursor is an
invisible 1x1 Xcursor. The colours are repeated in scripts/boot-screen.sh, and
the watermark in www/index.html is a separate vector copy of the logo.
"""
import math
import struct
from pathlib import Path

import cairocffi as cairo
from PIL import Image

HERE = Path(__file__).resolve().parent
BLUE = (0x1B / 255, 0x45 / 255, 0xC4 / 255)
CREAM = (0xFB / 255, 0xEF / 255, 0xDC / 255)
R, BOWL = 50, 78                 # corner radius; length of the B's straight runs
S = BOWL + R + 46                # where the S starts
MARK_W = S + 150


def logo_path(c):
    """One line that draws the B and runs into the S, in a 324 x 200 box."""
    c.move_to(BOWL, 100); c.line_to(0, 100)
    c.move_to(0, 100); c.line_to(0, 0); c.line_to(BOWL, 0)
    c.arc(BOWL, 50, R, -math.pi / 2, math.pi / 2)
    c.arc(BOWL, 150, R, -math.pi / 2, math.pi / 2)
    c.line_to(0, 200); c.line_to(0, 100)
    c.new_sub_path(); c.move_to(S + 150, 0); c.line_to(S + 50, 0)
    c.arc_negative(S + 50, 50, R, -math.pi / 2, math.pi / 2)
    c.line_to(S + 100, 100)
    c.arc(S + 100, 150, R, -math.pi / 2, math.pi / 2)
    c.line_to(BOWL, 200)


def render(w, h, scale, centre_y, size, text_y, lines):
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    c = cairo.Context(surface)
    c.set_source_rgb(*BLUE); c.paint()
    c.save()
    c.translate((w - MARK_W * scale) / 2, centre_y - 100 * scale); c.scale(scale, scale)
    c.set_line_join(cairo.LINE_JOIN_ROUND)
    for width, colour in ((58, CREAM), (34, BLUE), (14, CREAM)):  # three stripes
        logo_path(c); c.set_line_width(width); c.set_source_rgb(*colour); c.stroke()
    c.set_source_rgb(*BLUE); c.rectangle(MARK_W - 1.2, -31, 4, 62); c.fill()  # tidy the S's cut end
    c.restore()
    c.select_font_face("Poppins", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    c.set_font_size(size); c.set_source_rgb(*CREAM)
    for i, line in enumerate(lines):
        e = c.text_extents(line)
        c.move_to((w - e[2]) / 2 - e[0], text_y + i * size * 1.12); c.show_text(line)
    return Image.frombuffer("RGB", (w, h), bytes(surface.get_data()), "raw", "BGRX", surface.get_stride(), 1)


landscape = render(800, 480, 1.16, 190, 44, 418, ["Baumann Solutions"])
portrait = render(480, 800, 0.98, 320, 50, 540, ["Baumann", "Solutions"])
landscape.save(HERE / "boot-0.png")
landscape.rotate(180).save(HERE / "boot-180.png")
portrait.transpose(Image.Transpose.ROTATE_90).save(HERE / "boot-90.png")
portrait.transpose(Image.Transpose.ROTATE_270).save(HERE / "boot-270.png")
landscape.save(HERE / "upright-landscape.png")
portrait.save(HERE / "upright-portrait.png")
(HERE / "blank-cursor").write_bytes(
    struct.pack("<4sIII", b"Xcur", 16, 0x10000, 1) + struct.pack("<III", 0xFFFD0002, 24, 28)
    + struct.pack("<9I", 36, 0xFFFD0002, 24, 1, 1, 1, 0, 0, 0) + struct.pack("<I", 0))
