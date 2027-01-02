"""The menu bar icon: a Minecraft grass block (an isometric cube with a speckled texture) and a small status dot.

Pure data, no AppKit: `menubar_mac.py` fills these polygons with Cocoa, `svg()` draws the same thing for a preview and the tests.
The picture is 18 x 18 points with y pointing UP (Cocoa's way); `svg()` flips it.
"""
import zlib

SIZE = 18.0

# the cube's corners
T, UR, LR, B, LL, UL, C = (9, 16.5), (15.5, 12.75), (15.5, 5.25), (9, 1.5), (2.5, 5.25), (2.5, 12.75), (9, 9)
OUTLINE = (T, UR, LR, B, LL, UL)

# each face is a parallelogram: an origin and two edge vectors, cut into GRID x GRID texels
GRID = 6
FACES = {
    "top":   {"origin": UL, "u": (6.5, 3.75), "v": (6.5, -3.75), "shade": 1.00},
    "left":  {"origin": UL, "u": (6.5, -3.75), "v": (0.0, -7.5), "shade": 0.78},
    "right": {"origin": C, "u": (6.5, 3.75), "v": (0.0, -7.5), "shade": 0.58},
}

# dirt: o base, l light, d dark, g a grey pebble. grass: a base, b light, c dark. One letter per texel, row by row.
# The top is all grass; each side is dirt with a strip of grass along its top edge and a ragged fringe hanging below it.
PALETTE = {"o": (134, 96, 67), "l": (156, 117, 84), "d": (104, 73, 49), "g": (124, 116, 108),
           "a": (102, 170, 58), "b": (132, 198, 84), "c": (76, 132, 44)}
BASE = {"top": "a", "left": "o", "right": "o"}               # what shows through between texels
TEXELS = {
    "top":   ("abacab", "babbac", "cabaab", "abcaba", "baabca", "acbaab"),
    "left":  ("aabaaa", "aoaabo", "oldood", "dolgol", "lodood", "doldol"),
    "right": ("aaabaa", "oaaoab", "dolodo", "lodgol", "oldodo", "dolood"),
}
EXPAND = 1.1                                                  # texels overlap their neighbours a little: no hairline gaps

# the status dot sits on the cube's lower right corner
BADGE = (13.8, 4.2, 3.8)                 # centre x, centre y, radius (the dark edge must stay inside the 18 x 18 picture)
BADGE_RING = 0.8                         # width of the dark edge that keeps it readable on any menu bar
# after a crash it is a triangle with "!" instead: told apart without seeing red
CRASH_BADGE = ((13.0, 9.6), (17.55, 0.45), (8.45, 0.45))
CRASH_MARK = ((12.3, 3.4, 1.4, 3.6), (12.3, 1.3, 1.4, 1.4))        # x, y, width, height of the "!"

# level -> NSColor class method (menubar_mac) and a hex colour (svg preview)
LEVEL_COLOR = {"good": "systemGreenColor", "busy": "systemBlueColor", "warn": "systemOrangeColor",
               "bad": "systemRedColor", "off": "tertiaryLabelColor"}
LEVEL_HEX = {"good": "#30d158", "busy": "#0a84ff", "warn": "#ff9f0a", "bad": "#ff453a", "off": "#8e8e93"}


def shade(rgb, factor):
    return tuple(round(c * factor) for c in rgb)


def _point(face, i, j):
    f = FACES[face]
    (ox, oy), (ux, uy), (vx, vy) = f["origin"], f["u"], f["v"]
    return (ox + (i * ux + j * vx) / GRID, oy + (i * uy + j * vy) / GRID)


def face_polygon(face):
    """The whole face's four corners."""
    return [_point(face, 0, 0), _point(face, GRID, 0), _point(face, GRID, GRID), _point(face, 0, GRID)]


def face_color(face):
    return shade(PALETTE[BASE[face]], FACES[face]["shade"])


def texels(face):
    """[(polygon, (r, g, b))] for every texel of a face. Paint face_polygon() in face_color() first: it hides the hairline
    gaps that anti-aliasing leaves between neighbouring texels."""
    out = []
    for j, row in enumerate(TEXELS[face]):
        for i, letter in enumerate(row):
            poly = [_point(face, i, j), _point(face, i + 1, j), _point(face, i + 1, j + 1), _point(face, i, j + 1)]
            cx, cy = sum(x for x, _ in poly) / 4, sum(y for _, y in poly) / 4
            poly = [(cx + (x - cx) * EXPAND, cy + (y - cy) * EXPAND) for x, y in poly]
            out.append((poly, shade(PALETTE[letter], FACES[face]["shade"])))
    return out


XP_GREEN = (126, 217, 48)              # the colour of Minecraft's experience bar: bars with no opinion use it
OP_GOLD = (255, 170, 0)                # and of an operator's name

# a player's head: 8 x 8 pixels, the same every time for a name. h hair, s skin, w eye white, e eye, m mouth
HEAD = ("hhhhhhhh", "hhhhhhhh", "hssssssh", "swessews", "ssssssss", "sssmmsss", "ssssssss", "ssssssss")
SKINS = ((198, 134, 98), (232, 190, 160), (150, 100, 70), (120, 80, 55))
HAIRS = ((60, 40, 25), (30, 30, 30), (140, 95, 50), (200, 160, 70), (110, 60, 40), (170, 60, 40))
EYES = ((60, 90, 200), (60, 140, 70), (90, 60, 40))


def face(name):
    """(rows, {letter: rgb}) for a player's pixel head. Derived from the name only, so it never changes."""
    n = zlib.crc32(name.lower().encode())
    skin = SKINS[n % len(SKINS)]
    return HEAD, {"h": HAIRS[(n >> 4) % len(HAIRS)], "s": skin, "w": (245, 245, 245), "e": EYES[(n >> 8) % len(EYES)],
                  "m": shade(skin, 0.7)}


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def _pts(poly, flip=True):
    return " ".join(f"{x:.2f},{(SIZE - y if flip else y):.2f}" for x, y in poly)


def svg(level="good", px=72, dot=True):
    """The icon as an SVG string, `px` pixels square (for a preview and the tests)."""
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" viewBox="0 0 {SIZE:g} {SIZE:g}">']
    for face in FACES:
        parts.append(f'<polygon points="{_pts(face_polygon(face))}" fill="{_hex(face_color(face))}"/>')
        for poly, rgb in texels(face):
            parts.append(f'<polygon points="{_pts(poly)}" fill="{_hex(rgb)}"/>')
    parts.append(f'<polygon points="{_pts(OUTLINE)}" fill="none" stroke="#000" stroke-opacity="0.55" stroke-width="0.6" '
                 'stroke-linejoin="round"/>')
    if dot and level == "bad":
        parts.append(f'<polygon points="{_pts(CRASH_BADGE)}" fill="{LEVEL_HEX[level]}" stroke="#000" stroke-opacity="0.5" '
                     f'stroke-width="{BADGE_RING}" stroke-linejoin="round"/>')
        parts += [f'<rect x="{x}" y="{SIZE - y - h}" width="{w}" height="{h}" fill="#fff"/>' for x, y, w, h in CRASH_MARK]
    elif dot:
        cx, cy, r = BADGE
        parts.append(f'<circle cx="{cx}" cy="{SIZE - cy}" r="{r}" fill="{LEVEL_HEX[level]}" stroke="#000" '
                     f'stroke-opacity="0.5" stroke-width="{BADGE_RING}"/>')
    parts.append("</svg>")
    return "".join(parts)
