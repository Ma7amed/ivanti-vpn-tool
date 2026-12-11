"""Draws the VPN Tool icon: a flat charcoal lightning bolt on a yellow rounded tile.
Writes icon.png (512 px) and icon.ico (16-256 px) next to this file.
Needs:  pip install cairocffi pillow"""
import io
import math
import os

import cairocffi as cairo
from PIL import Image

TILE = "#FFC83D"     # yellow
BOLT = "#22252B"     # charcoal
HERE = os.path.dirname(os.path.abspath(__file__))


def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def draw(s):
    small = s < 32
    k = s / 512
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, s, s)
    ctx = cairo.Context(surf)
    ctx.set_antialias(cairo.ANTIALIAS_BEST)

    # rounded tile (no margin at tiny sizes so it reads bigger)
    pad = 16 * k if s >= 48 else 0
    r, x, w = 112 * k, pad, s - 2 * pad
    ctx.new_sub_path()
    ctx.arc(x + w - r, x + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, x + w - r, r, 0, math.pi / 2)
    ctx.arc(x + r, x + w - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, x + r, r, math.pi, 3 * math.pi / 2)
    ctx.close_path()
    ctx.set_source_rgb(*rgb(TILE))
    ctx.fill()

    # bolt (slightly bigger when tiny)
    pts = [(292, 92), (150, 290), (246, 290), (214, 420), (362, 214), (266, 214)]
    if small:
        pts = [(256 + (px - 256) * 1.1, 256 + (py - 256) * 1.1) for px, py in pts]
    ctx.move_to(pts[0][0] * k, pts[0][1] * k)
    for px, py in pts[1:]:
        ctx.line_to(px * k, py * k)
    ctx.close_path()
    ctx.set_source_rgb(*rgb(BOLT))
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.set_line_width((26 if small else 18) * k)
    ctx.fill_preserve()
    ctx.stroke()

    buf = io.BytesIO()
    surf.write_to_png(buf)
    buf.seek(0)
    return Image.open(buf).convert("RGBA")


if __name__ == "__main__":
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [draw(n) for n in sizes]
    draw(512).save(os.path.join(HERE, "icon.png"))
    frames[-1].save(os.path.join(HERE, "icon.ico"), format="ICO",
                    sizes=[(n, n) for n in sizes], append_images=frames[:-1])
    print("icon.png + icon.ico written")
