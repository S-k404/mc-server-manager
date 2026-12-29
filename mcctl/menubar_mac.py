"""The menu bar icon's Cocoa side (macOS, PyObjC). It draws what menupages.py describes and passes clicks and keys to menubar.py.

  * the status item: the grass block (menuicon.py) with a status dot (a triangle after a crash), and the number of players beside it
  * click: a popover with a world picker on top, four named tabs (Overview, Players, Settings, More), the page's rows in rounded
    cards, and Open Dashboard / Open mc serv / Quit at the bottom. Rows and buttons light up under the pointer and have a tip,
    the arrow keys, Return and Esc work, and VoiceOver gets an element for every region
  * a button says what it is doing at once, then shows a tick or why it failed
  * right click: a small menu (dashboard, mc serv, player count, keep the icon, quit)

Every helper method on an Objective-C class is marked @objc.python_method; the Objective-C names are the ones with underscores.
Everything AppKit calls runs inside guard(): a handler that throws is logged (logs/menubar.log) and the icon carries on.
"""
import contextlib
import os
import random
import sys
import threading
import time
import traceback

import AppKit
import objc
from AppKit import (NSAccessibilityElement, NSAlert, NSAppearance, NSApplication, NSAttributedString, NSBezierPath, NSColor, NSCursor,
                    NSEvent, NSFont, NSImage, NSImageSymbolConfiguration, NSMenu, NSMenuItem, NSMutableParagraphStyle, NSPopover,
                    NSStatusBar, NSTextField, NSTrackingArea, NSView, NSViewController, NSWindow)
from Foundation import NSMakePoint, NSMakeRect, NSNotificationCenter, NSObject, NSZeroRect
from PyObjCTools import AppHelper

from . import agent, cat, errlog, menubar, menuicon, platform
from . import menupages as pg
from . import remote, uuidmigrate  # noqa: F401 - loaded now, not at the first click: an icon held on old code stays on it

PAD = pg.PAD                      # inside a card: the left and right edge of the text
TEXT, NAME, BIG = 13, 14, 18      # text sizes: rows, names, the state in the Overview's card
LABEL_W = 100                     # the label column of a row
KEYS = {123: "left", 124: "right", 125: "down", 126: "up", 48: "next", 36: "press", 76: "press", 49: "press", 53: "escape"}

NSTextAlignmentLeft, NSTextAlignmentCenter, NSTextAlignmentRight = (AppKit.NSTextAlignmentLeft, AppKit.NSTextAlignmentCenter,
                                                                    AppKit.NSTextAlignmentRight)   # not the same numbers as on iOS
NSLineBreakByWordWrapping, NSLineBreakByTruncatingTail = AppKit.NSLineBreakByWordWrapping, AppKit.NSLineBreakByTruncatingTail


# ---------- surviving our own mistakes ----------
_reported = set()


def problem(where, exc):
    """Log an exception the icon survived: once per kind, so a handler that fails on every redraw cannot fill the disk. The line
    starts "menubar problem:" so `mc menubar status` shows it under the log's other lines."""
    key = (where, type(exc).__name__, str(exc)[:100])
    if key in _reported or len(_reported) >= 100:
        return
    _reported.add(key)
    print(f"menubar problem: {where} failed: {type(exc).__name__}: {exc}", flush=True)
    traceback.print_exception(exc, file=sys.stdout)
    sys.stdout.flush()
    errlog.record(exc, ["menubar", where])


@contextlib.contextmanager
def guard(where):
    """Wrap the body of anything AppKit calls (a click, a redraw, a delegate method). An exception that escapes into AppKit can end
    the process, and with it the icon; here it is logged and the icon carries on. (A context manager and not a decorator: PyObjC
    works out an Objective-C method's signature from the Python function's own arguments, which a wrapper would hide.)"""
    try:
        yield
    except Exception as e:                                         # noqa: BLE001
        problem(where, e)


# ---------- colours, fonts, images ----------
def srgb(rgb, alpha=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0, alpha)


def soft(alpha):
    """The text colour at a low opacity: a panel, a hairline or an empty gauge that suits light and dark mode alike."""
    return NSColor.labelColor().colorWithAlphaComponent_(alpha)


def level_color(level):
    """The system colour for a level; "" is the experience-bar green (a gauge with no opinion)."""
    return srgb(menuicon.XP_GREEN) if not level else getattr(NSColor, menuicon.LEVEL_COLOR[level])()


def font(size, weight=AppKit.NSFontWeightRegular, digits=False, mono=False):
    make = (NSFont.monospacedSystemFontOfSize_weight_ if mono else
            NSFont.monospacedDigitSystemFontOfSize_weight_ if digits else NSFont.systemFontOfSize_weight_)
    return make(size, weight)


def symbol(name, description=None):
    """An SF Symbol (macOS 11+), or None where there isn't one."""
    make = getattr(NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
    return make(name, description) if make else None


_tinted = {}


def tinted(name, color_name, points=12):
    """A symbol painted in one of NSColor's dynamic colours (template images would draw black). Two names, "white|systemRed...",
    paint the mark inside a filled symbol and the shape around it."""
    key = (name, color_name, points)
    if key not in _tinted:
        img = symbol(name)
        if img is not None:
            try:
                size = NSImageSymbolConfiguration.configurationWithPointSize_weight_(points, AppKit.NSFontWeightMedium)
                paint = NSImageSymbolConfiguration.configurationWithPaletteColors_([getattr(NSColor, c)() for c in color_name.split("|")])
                img = img.imageWithSymbolConfiguration_(size.configurationByApplyingConfiguration_(paint))
            except Exception:                                      # noqa: BLE001 - an untinted glyph beats none
                pass
        _tinted[key] = img
    return _tinted[key]


def path_of(points, k=1.0):
    path = NSBezierPath.bezierPath()
    for i, (x, y) in enumerate(points):
        (path.moveToPoint_ if i == 0 else path.lineToPoint_)(NSMakePoint(x * k, y * k))
    path.closePath()
    return path


def fill_polygon(points, k, color):
    color.setFill()
    path_of(points, k).fill()


def paint_cube(size, level, dot):
    """Draw the grass block into the current graphics context, `size` points wide."""
    k = size / menuicon.SIZE
    for face in menuicon.FACES:
        fill_polygon(menuicon.face_polygon(face), k, srgb(menuicon.face_color(face)))
        for poly, rgb in menuicon.texels(face):
            fill_polygon(poly, k, srgb(rgb))
    NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.55).setStroke()
    edge = path_of(menuicon.OUTLINE, k)
    edge.setLineWidth_(0.6 * k)
    edge.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
    edge.stroke()
    if not dot:
        return
    cx, cy, r = menuicon.BADGE
    if level == "bad":                                      # a crash is a triangle with "!": told apart without its colour
        badge = path_of(menuicon.CRASH_BADGE, k)
    else:
        badge = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect((cx - r) * k, (cy - r) * k, 2 * r * k, 2 * r * k))
    level_color(level).setFill()
    badge.fill()
    NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.5).setStroke()
    badge.setLineWidth_(menuicon.BADGE_RING * k)
    badge.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
    badge.stroke()
    if level == "bad":
        for x, y, w, h in menuicon.CRASH_MARK:
            NSColor.whiteColor().setFill()
            NSBezierPath.fillRect_(NSMakeRect(x * k, y * k, w * k, h * k))


_images = {}
DRAW = {"ok": 0, "failed": 0}      # how often AppKit asked for the icon and what came of it: 0 and 0 means it was never displayed


def cube_image(level="good", dot=True, size=18.0):
    """The grass block as an image. A drawing handler, so the status dot's system colour follows light and dark mode."""
    key = (level, dot, size)
    if key not in _images:
        def draw(rect):
            try:
                paint_cube(size, level, dot)
            except Exception as e:                                 # noqa: BLE001 - counted and logged; AppKit is told "not drawn"
                DRAW["failed"] += 1
                problem("icon", e)
                return False
            DRAW["ok"] += 1
            return True
        _images[key] = NSImage.imageWithSize_flipped_drawingHandler_((size, size), False, draw)
    return _images[key]


# ---------- drawing helpers ----------
def attributed(text, fnt, color, align=NSTextAlignmentLeft, wrap=False, kern=0.0):
    para = NSMutableParagraphStyle.alloc().init()
    para.setAlignment_(align)
    para.setLineBreakMode_(NSLineBreakByWordWrapping if wrap else NSLineBreakByTruncatingTail)
    attrs = {AppKit.NSFontAttributeName: fnt, AppKit.NSForegroundColorAttributeName: color,
             AppKit.NSParagraphStyleAttributeName: para}
    if kern:
        attrs[AppKit.NSKernAttributeName] = kern
    return NSAttributedString.alloc().initWithString_attributes_(text, attrs)


def text_width(text, fnt):
    return attributed(text, fnt, NSColor.labelColor()).size().width


def draw_text(text, x, y, w, h, fnt, color, align=NSTextAlignmentLeft, wrap=False, kern=0.0):
    """One line (or a wrapped block) of text in a box, vertically centred for a single line."""
    astr = attributed(text, fnt, color, align, wrap, kern)
    if wrap:
        astr.drawInRect_(NSMakeRect(x, y, w, h))
    else:
        astr.drawInRect_(NSMakeRect(x, y + (h - astr.size().height) / 2, w, astr.size().height))


def draw_image(img, x, y, w, h):
    img.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(NSMakeRect(x, y, w, h), NSZeroRect,
                                                                     AppKit.NSCompositingOperationSourceOver, 1.0, True, None)


def draw_symbol(img, cx, cy, box):
    """A symbol centred on (cx, cy), scaled to fit a square box without bending it."""
    size = img.size()
    k = min(box / max(size.width, 1), box / max(size.height, 1))
    draw_image(img, cx - size.width * k / 2, cy - size.height * k / 2, size.width * k, size.height * k)


def fill_round(x, y, w, h, radius, color):
    color.setFill()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(x, y, w, h), radius, radius).fill()


def stroke_round(x, y, w, h, radius, color, width=1.0):
    color.setStroke()
    path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(x + 0.5, y + 0.5, w - 1, h - 1), radius, radius)
    path.setLineWidth_(width)
    path.stroke()


def label_color():
    return NSColor.labelColor()


def quiet_color():
    return NSColor.secondaryLabelColor()


def shade_for(state, idle=0.07):
    """A fill for something that can be clicked: stronger under the pointer, stronger still while pressed."""
    return soft({"down": 0.18, "hover": 0.13}.get(state, idle))


def draw_status(cx, cy, r, level):
    """The state as a shape and a colour: a triangle with "!" for a crash, a hollow ring for off, else a filled dot."""
    if level == "bad":
        top, base, half = cy - r - 1.0, cy + r - 0.5, r + 1.5                                   # y grows downwards here
        level_color(level).setFill()
        path_of(((cx, top), (cx + half, base), (cx - half, base))).fill()
        NSColor.whiteColor().setFill()
        NSBezierPath.fillRect_(NSMakeRect(cx - 0.9, cy - r + 2.0, 1.8, r - 0.8))
        NSBezierPath.fillRect_(NSMakeRect(cx - 0.9, base - 2.8, 1.8, 1.8))
    elif level == "off":
        stroke_round(cx - r, cy - r, 2 * r, 2 * r, r, quiet_color(), 1.6)
    else:
        fill_round(cx - r, cy - r, 2 * r, 2 * r, r, level_color(level))


def draw_chevron(name, cx, cy, size=11):
    glyph = tinted(name, "secondaryLabelColor", size)
    if glyph is not None:
        draw_symbol(glyph, cx, cy, size)


def draw_button(r, label, symbol_name, state=None, primary=False, enabled=True):
    """A rounded button with a glyph and a word, drawn in the region's own rectangle. The primary one is tinted green."""
    color_name = "labelColor" if enabled else "secondaryLabelColor"
    state = state if enabled else None
    if primary and enabled:
        fill = NSColor.systemGreenColor().colorWithAlphaComponent_({"down": 0.55, "hover": 0.45}.get(state, 0.32))
    else:
        fill = shade_for(state, 0.08 if enabled else 0.04)
    fill_round(r.x, r.y, r.w, r.h, 8, fill)
    stroke_round(r.x, r.y, r.w, r.h, 8, NSColor.systemGreenColor() if primary and enabled else soft(0.14 if enabled else 0.08))
    fnt = font(TEXT, AppKit.NSFontWeightMedium)
    word = text_width(label, fnt)
    glyph = tinted(symbol_name, color_name) if word + 26 <= r.w else None                  # a narrow button keeps its word
    total = word + (19 if glyph is not None else 0)
    x = r.x + max(4, (r.w - total) / 2)
    if glyph is not None:
        draw_symbol(glyph, x + 7, r.y + r.h / 2, 14)
        x += 19
    draw_text(label, x, r.y, min(word + 4, r.x + r.w - x), r.h, fnt, getattr(NSColor, color_name)())


# ---------- painting the blocks of a page ----------
def paint_section(view, p):
    draw_text(p.block.label, PAD, p.y + p.h - 21, pg.PAGE_W - PAD, 18, font(TEXT, AppKit.NSFontWeightSemibold), quiet_color())


def paint_banner(view, p):
    b = p.block
    fill_round(0, p.y, pg.PAGE_W, p.h - 4, 8, level_color(b.level).colorWithAlphaComponent_(0.16))
    mid = p.y + (p.h - 4) / 2
    draw_status(PAD + 5, mid, 5.5, b.level)
    draw_text(b.label, PAD + 18, p.y, pg.PAGE_W - 2 * PAD - 32, p.h - 4, font(TEXT, AppKit.NSFontWeightMedium), label_color())
    if b.action:
        draw_chevron("chevron.right", pg.PAGE_W - PAD - 4, mid)


def paint_kv(view, p):
    b = p.block
    flashed = bool(b.copy) and view.flash == b.copy
    shown, fnt = ("Copied" if flashed else b.value), font(TEXT, digits=True)
    label_w = max(LABEL_W, min(text_width(b.label, font(TEXT)) + 12, 170))
    mark = "checkmark" if flashed else "doc.on.doc" if b.copy else "chevron.right" if b.action else None
    right = pg.PAGE_W - PAD - (22 if mark else 0)
    room = right - PAD - label_w
    if b.level and not flashed:
        fill_round(right - min(text_width(shown, fnt), room - 14) - 13, p.y + p.h / 2 - 3.5, 7, 7, 3.5, level_color(b.level))
    draw_text(b.label, PAD, p.y, label_w, p.h, font(TEXT), quiet_color())
    draw_text(shown, PAD + label_w, p.y, room, p.h, fnt, label_color(), NSTextAlignmentRight)
    if mark:
        draw_chevron(mark, pg.PAGE_W - PAD - 7, p.y + p.h / 2, 13)


XP_SEGMENTS = 24


def paint_bar(view, p):
    """A gauge drawn like the game's experience bar: a row of small blocks, lit from the left."""
    b = p.block
    draw_text(b.label, PAD, p.y + 4, LABEL_W, 19, font(TEXT), quiet_color())
    draw_text(b.value, PAD + LABEL_W, p.y + 4, pg.PAGE_W - 2 * PAD - LABEL_W, 19, font(TEXT, digits=True), label_color(),
              NSTextAlignmentRight)
    gap = 2.0
    seg = (pg.PAGE_W - 2 * PAD - gap * (XP_SEGMENTS - 1)) / XP_SEGMENTS
    lit = min(XP_SEGMENTS, max(1 if b.frac > 0 else 0, round(b.frac * XP_SEGMENTS)))
    color = level_color(b.level)
    for i in range(XP_SEGMENTS):
        fill_round(PAD + i * (seg + gap), p.y + 28, seg, 6, 1, color if i < lit else soft(0.12))


def draw_bars(values, x, y, w, h, color, count=30, gap=1.5):
    """A row of small blocks, one per sample, as tall as the sample: the game's own look for a chart."""
    seg = (w - gap * (count - 1)) / count
    top = max(max(values, default=0), 1e-9)
    shown = list(values)[-count:]
    for i in range(count):
        fill_round(x + i * (seg + gap), y + h - 1.5, seg, 1.5, 0.5, soft(0.12))              # the floor, where there is no sample yet
    for i, v in enumerate(shown):
        height = max(2.0, v / top * h)
        fill_round(x + (count - len(shown) + i) * (seg + gap), y + h - height, seg, height, 1, color)


def paint_hero(view, p):
    """The state in big letters, what the server is, and the last hour of players as a chart."""
    b = p.block
    h = p.h - 8
    fill_round(0, p.y, pg.PAGE_W, h, 8, soft(0.055))
    stroke_round(0, p.y, pg.PAGE_W, h, 8, soft(0.10))
    draw_status(PAD + 6, p.y + 21, 6.5, b.level)
    big = font(BIG, AppKit.NSFontWeightSemibold, digits=True)             # even digits: a countdown doesn't make the chart twitch
    chart = pg.hero_chart(text_width(b.label, big)) if b.values else None
    word_room = (chart[0] - pg.HERO_CHART_GAP if chart else pg.PAGE_W - PAD) - (PAD + pg.HERO_DOT)
    draw_text(b.label, PAD + pg.HERO_DOT, p.y + 8, word_room, 26, big, label_color())
    draw_text(b.value, PAD, p.y + 38, (pg.HERO_CHART_X if chart else pg.PAGE_W) - 2 * PAD, 20, font(TEXT), quiet_color())
    if chart:
        x, w, gap = chart
        draw_bars(b.values, x, p.y + 9, w, 26, level_color("good"), gap=gap)
        draw_text(b.tag, pg.HERO_CHART_X, p.y + 40, pg.PAGE_W - pg.HERO_CHART_X - PAD, 18, font(TEXT), quiet_color(),
                  NSTextAlignmentRight)


def paint_spark(view, p):
    b = p.block
    draw_text(b.label, PAD, p.y + 3, LABEL_W, 18, font(TEXT), quiet_color())
    draw_text(b.value, PAD + LABEL_W, p.y + 3, pg.PAGE_W - 2 * PAD - LABEL_W, 18, font(TEXT, digits=True), label_color(),
              NSTextAlignmentRight)
    draw_bars(b.values, PAD, p.y + 23, pg.PAGE_W - 2 * PAD, 12, level_color(b.level))


def paint_stepper(view, p):
    """[ - ] value [ + ]: the two buttons are the block's regions; a button at its limit is dimmed."""
    b = p.block
    minus, plus = p.regions
    draw_text(b.label, PAD, p.y, minus.x - PAD - 4, p.h, font(TEXT), label_color())
    for button, r in zip(b.buttons, p.regions):
        fill_round(r.x, r.y, r.w, r.h, 7, shade_for(view.state_of(r), 0.08 if button.enabled else 0.03))
        glyph = tinted(button.symbol, "labelColor" if button.enabled else "secondaryLabelColor", 12)
        if glyph is not None:
            draw_symbol(glyph, r.x + r.w / 2, r.y + r.h / 2, 12)
    draw_text(b.value, minus.x + minus.w + 2, p.y, plus.x - minus.x - minus.w - 4, p.h,
              font(TEXT, AppKit.NSFontWeightMedium, digits=True), label_color(), NSTextAlignmentCenter)


def paint_tabs(view, p):
    """The small tabs inside Settings and More: the open one is filled and heavier."""
    fill_round(0, p.y + 4, pg.PAGE_W, pg.TAB_H, 8, soft(0.04))
    for button, r in zip(p.block.buttons, p.regions):
        on, state = button.primary, view.state_of(r)
        if on or state:
            fill_round(r.x, r.y, r.w, r.h, 8, soft(0.15) if on else shade_for(state))
        draw_text(button.label, r.x, r.y, r.w, r.h, font(TEXT, AppKit.NSFontWeightSemibold if on else AppKit.NSFontWeightRegular),
                  label_color() if on else quiet_color(), NSTextAlignmentCenter)


def paint_player(view, p):
    b = p.block
    rows, colors = menuicon.face(b.label)
    side, x0, y0 = 22.0, PAD, p.y + (p.h - 22.0) / 2
    px = side / len(rows)
    for j, row in enumerate(rows):                                   # the pixel head: the same one for a name every time
        for i, letter in enumerate(row):
            srgb(colors[letter]).setFill()
            NSBezierPath.fillRect_(NSMakeRect(x0 + i * px, y0 + j * px, px + 0.3, px + 0.3))
    stroke_round(x0, y0, side, side, 2, soft(0.18))
    draw_text(b.label, PAD + side + 10, p.y, pg.PAGE_W - 2 * PAD - side - 50, p.h, font(NAME), label_color())
    if b.tag:
        fill_round(pg.PAGE_W - PAD - 32, p.y + (p.h - 18) / 2, 32, 18, 4, srgb(menuicon.OP_GOLD, 0.35))
        draw_text(b.tag, pg.PAGE_W - PAD - 32, p.y + (p.h - 18) / 2, 32, 18, font(TEXT, AppKit.NSFontWeightSemibold), label_color(),
                  NSTextAlignmentCenter)


def paint_event(view, p):
    b = p.block
    draw_text(b.label, PAD, p.y, 44, p.h, font(TEXT, digits=True), quiet_color())
    if b.level:
        fill_round(PAD + 48, p.y + p.h / 2 - 3.5, 7, 7, 3.5, level_color(b.level))
    draw_text(b.value, PAD + 62, p.y, pg.PAGE_W - 2 * PAD - 62, p.h, font(TEXT), label_color())


def paint_more(view, p):
    b = p.block
    draw_text(b.label, PAD, p.y, pg.PAGE_W - 2 * PAD - 20, p.h, font(TEXT), quiet_color())
    if b.action:
        draw_chevron("chevron.up" if b.action == "scroll" and b.arg.startswith("-") else "chevron.down",
                     pg.PAGE_W - PAD - 7, p.y + p.h / 2)


def paint_toggle(view, p):
    b = p.block
    on = b.value == "on"
    draw_text(b.label, PAD, p.y, pg.PAGE_W - 2 * PAD - 46, p.h, font(TEXT), label_color())
    x, y = pg.PAGE_W - PAD - 36, p.y + (p.h - 20) / 2
    fill_round(x, y, 36, 20, 10, NSColor.controlAccentColor() if on else soft(0.25))
    fill_round(x + (18 if on else 2), y + 2, 16, 16, 8, NSColor.whiteColor())


def paint_hint(view, p):
    draw_text(p.block.label, PAD, p.y + 4, pg.PAGE_W - 2 * PAD, p.h - 4, font(TEXT), quiet_color(), wrap=True)


def paint_note(view, p):
    b = p.block
    draw_text(b.label, 0, p.y + 24, pg.PAGE_W, 22, font(NAME, AppKit.NSFontWeightSemibold), label_color(), NSTextAlignmentCenter)
    if b.value:
        draw_text(b.value, 20, p.y + 50, pg.PAGE_W - 40, 40, font(TEXT), quiet_color(), NSTextAlignmentCenter, wrap=True)


def paint_cat(view, p):
    """The ASCII cat, in a monospaced font, centred as one block (centring each line would bend the art)."""
    astr = attributed(p.block.label, font(TEXT, mono=True), quiet_color())
    size = astr.size()
    astr.drawInRect_(NSMakeRect((pg.PAGE_W - size.width) / 2, p.y + (p.h - size.height) / 2, size.width + 8, size.height + 2))


def paint_message(view, p):
    """How the last button went: a tick, or a red mark and the reason."""
    b = p.block
    good = b.level == "good"
    color = NSColor.systemGreenColor() if good else NSColor.systemRedColor()
    fill_round(0, p.y + 2, pg.PAGE_W, p.h - 4, 8, color.colorWithAlphaComponent_(0.14))
    glyph = tinted("checkmark.circle.fill" if good else "xmark.octagon.fill",
                   "whiteColor|systemGreenColor" if good else "whiteColor|systemRedColor", 14)
    if glyph is not None:
        draw_symbol(glyph, PAD + 7, p.y + 16, 15)
    lines = pg.message_lines(b.label)
    top = p.y + (p.h - 18 * len(lines)) / 2
    for i, line in enumerate(lines):
        draw_text(line, PAD + 22, top + 18 * i, pg.PAGE_W - 2 * PAD - 22, 18, font(TEXT), label_color())


def paint_world(view, p):
    """A world in the list: its state, name and what it is doing, and its Start or Stop."""
    b = p.block
    button, row = p.regions
    if b.tag == "current":
        fill_round(3, p.y + 9, 3, p.h - 18, 1.5, NSColor.controlAccentColor())
    draw_status(PAD + 6, p.y + p.h / 2, 5.5, b.level)
    left = PAD + 20
    draw_text(b.label, left, p.y + 4, button.x - left - 8, 19,
              font(NAME, AppKit.NSFontWeightSemibold if b.tag == "current" else AppKit.NSFontWeightRegular), label_color())
    draw_text(b.value, left, p.y + 23, button.x - left - 8, 18, font(TEXT), quiet_color())
    bt = b.buttons[0]
    draw_button(button, bt.label, bt.symbol, view.state_of(button), bt.primary, bt.enabled)


def paint_buttons(view, p):
    for button, r in zip(p.block.buttons, p.regions):
        draw_button(r, button.label, button.symbol, view.state_of(r), button.primary, button.enabled)


PAINT = {"section": paint_section, "banner": paint_banner, "hero": paint_hero, "kv": paint_kv, "bar": paint_bar,
         "spark": paint_spark, "stepper": paint_stepper, "player": paint_player, "event": paint_event, "more": paint_more,
         "toggle": paint_toggle, "tabs": paint_tabs, "hint": paint_hint, "note": paint_note, "cat": paint_cat,
         "message": paint_message, "world": paint_world, "buttons": paint_buttons}
ROW_KINDS = ("kv", "toggle", "more", "banner", "message", "world")      # their whole row lights up; buttons paint their own


# ---------- VoiceOver ----------
class McElement(NSAccessibilityElement):
    """One thing VoiceOver can land on: a region (which it can press) or a line of text."""
    mc_view = None
    mc_region = None
    mc_rect = (0, 0, 0, 0)

    def accessibilityPerformPress(self):
        with guard("voiceover"):
            view, region = self.mc_view, self.mc_region
            if region is not None and region.action and view.owner is not None:
                view.owner.clicked(region)
                return True
        return False

    def accessibilityFrame(self):
        with guard("voiceover"):
            view = self.mc_view
            return view.window().convertRectToScreen_(view.convertRect_toView_(NSMakeRect(*self.mc_rect), None))
        return NSZeroRect


def role_of(region):
    if region is None:
        return AppKit.NSAccessibilityStaticTextRole
    return {"check": AppKit.NSAccessibilityCheckBoxRole, "tab": AppKit.NSAccessibilityRadioButtonRole}.get(
        region.role, AppKit.NSAccessibilityButtonRole)


# ---------- views ----------
class McRoot(NSView):
    """The popover's whole content: it takes the keyboard, and in preview pictures paints a plain background."""
    owner = None
    backdrop = False

    def isFlipped(self):
        return True

    def acceptsFirstResponder(self):
        return True

    def drawRect_(self, rect):
        with guard("draw"):
            if self.backdrop:
                NSColor.windowBackgroundColor().setFill()
                NSBezierPath.fillRect_(NSMakeRect(0, 0, pg.POP_W, pg.POP_H))

    def keyDown_(self, event):
        with guard("key"):
            if self.owner is not None:
                self.owner.key(event.keyCode(), bool(event.modifierFlags() & AppKit.NSEventModifierFlagShift))

    def cancelOperation_(self, sender):
        with guard("escape"):
            if self.owner is not None:
                self.owner.key(53)


class McClickable(NSView):
    """A view whose clickable regions come from menupages. Clicks are resolved with pg.hit_regions(), so the rule is tested
    without a screen. A region with no action (a disabled button) still swallows the click."""
    pressed = None
    hover = None
    owner = None
    flash = None                 # the text just copied (its row says "Copied" for a moment)
    name = ""                    # which of the three bands this is (the keyboard's focus is per band)
    spoken_as = ""
    elements = ()
    element_key = None

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, event):
        return True

    @objc.python_method
    def regions(self):
        return ()

    @objc.python_method
    def texts(self):
        """[(rect, words)] for what VoiceOver reads that is not a region."""
        return []

    @objc.python_method
    def state_of(self, r):
        if not r.action:
            return None
        return "down" if self.pressed == r else "hover" if self.hover == r else None

    @objc.python_method
    def region_at(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        return pg.hit_regions(self.regions(), point.x, point.y)

    @objc.python_method
    def point_at(self, region):
        if region != self.hover:
            self.hover = region
            self.setNeedsDisplay_(True)

    def mouseDown_(self, event):
        with guard("click"):
            region = self.region_at(event)
            self.pressed = region if region and region.action else None
            if self.owner is not None:
                self.owner.drop_focus()                               # the mouse has taken over: no keyboard ring
            self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        with guard("click"):
            region, was = self.region_at(event), self.pressed
            self.pressed = None
            self.setNeedsDisplay_(True)
            if region and region.action and region == was and self.owner is not None:
                self.owner.clicked(region)

    def mouseMoved_(self, event):
        with guard("hover"):
            self.point_at(self.region_at(event))

    def mouseEntered_(self, event):
        with guard("hover"):
            self.point_at(self.region_at(event))

    def mouseExited_(self, event):
        with guard("hover"):
            self.point_at(None)

    def resetCursorRects(self):
        with guard("cursor"):
            for r in self.regions():
                if r.action:
                    self.addCursorRect_cursor_(NSMakeRect(r.x, r.y, r.w, r.h), NSCursor.pointingHandCursor())

    def view_stringForToolTip_point_userData_(self, view, tag, point, data):
        with guard("tip"):
            region = pg.hit_regions(self.regions(), point.x, point.y)
            return region.tip if region else ""
        return ""

    @objc.python_method
    def draw_highlights(self, placed):
        for p in placed:
            if p.block.kind in ROW_KINDS:
                for r in p.regions:
                    if p.block.kind == "world" and r.action != "world":
                        continue                                      # its button paints itself
                    state = self.state_of(r)
                    if state:
                        fill_round(r.x, r.y, r.w, r.h, 8, shade_for(state))

    @objc.python_method
    def draw_focus(self):
        r = self.owner.focused_in(self.name) if self.owner is not None else None
        if r is not None:
            stroke_round(r.x + 1, r.y + 1, r.w - 2, r.h - 2, 8, NSColor.keyboardFocusIndicatorColor(), 2.5)

    @objc.python_method
    def refresh(self):
        self.setNeedsDisplay_(True)
        if self.window() is not None:
            self.window().invalidateCursorRectsForView_(self)
        self.removeAllToolTips()
        for r in self.regions():
            if r.tip:
                self.addToolTipRect_owner_userData_(NSMakeRect(r.x, r.y, r.w, r.h), self, None)
        with guard("voiceover"):
            self.describe()

    @objc.python_method
    def describe(self):
        """Give VoiceOver an element per region and per line of text. Rebuilt only when something changed, so its cursor stays put."""
        items = [(r, (r.x, r.y, r.w, r.h), r.spoken or r.tip, r.on) for r in self.regions()]
        items += [(None, rect, words, False) for rect, words in self.texts()]
        items.sort(key=lambda item: (item[1][1], item[1][0]))
        key = tuple((rect, words, on, r is not None and r.action, r and r.arg) for r, rect, words, on in items)
        if key == self.element_key:
            return
        self.element_key, built = key, []
        for region, rect, words, on in items:
            element = McElement.alloc().init()
            element.mc_view, element.mc_region, element.mc_rect = self, region, rect
            element.setAccessibilityRole_(role_of(region))
            element.setAccessibilityLabel_(words)
            element.setAccessibilityParent_(self)
            if region is not None:
                element.setAccessibilityEnabled_(bool(region.action))
                if region.role != "button":
                    element.setAccessibilityValue_(1 if on else 0)
            built.append(element)
        self.elements = tuple(built)
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        self.setAccessibilityLabel_(self.spoken_as)
        self.setAccessibilityChildren_(list(built))


class McHeader(McClickable):
    """The world picker and, under it, the four tabs."""
    name, spoken_as = "header", "World and tabs"
    world, word, lv = "No worlds yet", "", "off"
    page = "overview"
    list_open = False
    listed = ()                  # the header's regions, as laid out by menupages

    @objc.python_method
    def regions(self):
        return self.listed

    def drawRect_(self, rect):
        with guard("draw"):
            for r in self.listed:
                if r.action == "worlds":
                    self.draw_picker(r)
                else:
                    state = self.state_of(r)
                    if r.on or state:
                        fill_round(r.x, r.y, r.w, r.h, 8, soft(0.15) if r.on else shade_for(state))
                    draw_text(pg.TAB_TITLES[r.arg], r.x, r.y, r.w, r.h,
                              font(TEXT, AppKit.NSFontWeightSemibold if r.on else AppKit.NSFontWeightRegular),
                              label_color() if r.on else quiet_color(), NSTextAlignmentCenter)
            self.draw_focus()

    @objc.python_method
    def draw_picker(self, r):
        fill_round(r.x, r.y, r.w, r.h, 10, shade_for(self.state_of(r)))
        stroke_round(r.x, r.y, r.w, r.h, 10, soft(0.14))
        draw_status(r.x + 18, r.y + r.h / 2, 6.5, self.lv)
        fnt = font(TEXT)
        width = min(text_width(self.word, fnt), 150) if self.word else 0
        right = r.x + r.w - 32
        draw_text(self.word, right - width, r.y, width + 2, r.h, fnt, quiet_color(), NSTextAlignmentRight)
        draw_text(self.world, r.x + 34, r.y, right - width - 10 - (r.x + 34), r.h, font(NAME, AppKit.NSFontWeightSemibold),
                  label_color())
        draw_chevron("chevron.up" if self.list_open else "chevron.down", r.x + r.w - 16, r.y + r.h / 2, 12)


class McPage(McClickable):
    """One page of blocks, in cards (a tab's page, or the list of worlds)."""
    name, spoken_as = "page", "Page"
    placed = ()

    @objc.python_method
    def regions(self):
        return [r for p in self.placed for r in p.regions]

    @objc.python_method
    def texts(self):
        return [((0, p.y, pg.PAGE_W, p.h), pg.spoken(p.block)) for p in self.placed
                if (not p.regions or p.block.kind == "world") and pg.spoken(p.block) and p.block.kind != "world"]

    def drawRect_(self, rect):
        with guard("draw"):
            for y, h, lines in pg.cards(self.placed):
                fill_round(0, y, pg.PAGE_W, h, 8, soft(0.055))
                stroke_round(0, y, pg.PAGE_W, h, 8, soft(0.10))
                for line in lines:
                    soft(0.08).setFill()
                    NSBezierPath.fillRect_(NSMakeRect(PAD, line, pg.PAGE_W - 2 * PAD, 1))
        with guard("draw"):
            self.draw_highlights(self.placed)
        for p in self.placed:                                      # one block that cannot be painted must not blank the others
            with guard("draw"):
                PAINT[p.block.kind](self, p)
        with guard("draw"):
            self.draw_focus()

    def scrollWheel_(self, event):
        with guard("scroll"):
            if self.owner is not None and self.owner.list_open:
                delta = event.scrollingDeltaY()
                if delta:
                    self.owner.scroll(-1 if delta > 0 else 1)

    @objc.python_method
    def show(self, placed):
        self.placed = placed
        self.hover = None if self.hover not in self.regions() else self.hover
        self.refresh()

    @objc.python_method
    def copied(self, text):
        self.flash = text
        self.setNeedsDisplay_(True)
        AppHelper.callLater(1.2, self.clear_flash)

    @objc.python_method
    def clear_flash(self):
        with guard("copied flash"):
            self.flash = None
            self.setNeedsDisplay_(True)


class McFooter(McClickable):
    """A hairline and the text actions: Open Dashboard, Open mc serv while its page answers, and Quit."""
    name, spoken_as = "footer", "Actions"
    server = ""
    portal = ""

    @objc.python_method
    def regions(self):
        return pg.footer(self.server, self.portal)

    def drawRect_(self, rect):
        with guard("draw"):
            soft(0.10).setFill()
            NSBezierPath.fillRect_(NSMakeRect(pg.PAGE_X, 0, pg.PAGE_W, 1))
            align = {"dashboard": NSTextAlignmentLeft, "portal": NSTextAlignmentCenter, "quit": NSTextAlignmentRight}
            for r in self.regions():
                state = self.state_of(r)
                if state:
                    fill_round(r.x, r.y + 3, r.w, r.h - 4, 7, shade_for(state))
                draw_text(pg.FOOTER_LABELS[r.action], r.x + PAD, r.y + 1, r.w - 2 * PAD, r.h - 1, font(TEXT),
                          label_color() if state else quiet_color(), align[r.action])
            self.draw_focus()


# ---------- the controller ----------
class Poller(threading.Thread):
    """Asks the Collector for a snapshot every few seconds (faster while the popover is open, every second while something is
    starting or stopping) and hands it to the main thread. Also decides when the icon leaves (nothing left, and it was told not to
    stay) and when the code changed under it (restart itself).

    Nothing in a pass may end this thread: a frozen icon that neither updates nor leaves is worse than a noisy log. Whatever goes
    wrong is logged once (problem()) and the next pass tries again."""
    RECHECK = 30           # seconds between "does the new code import yet?" checks while it does not
    SETTLE = 10            # the source must have stayed the same this long before the icon restarts into it

    def __init__(self, owner, collector, stay):
        super().__init__(daemon=True, name="menubar-poll")
        self.owner, self.collector, self.stay = owner, collector, stay
        self.nudge = threading.Event()
        self.open = False
        self.hurry = False                                        # something is starting or stopping
        self.done = False
        self.started = self.last_alive = time.monotonic()
        self.stamp = agent.code_stamp()
        self.recheck_at = 0.0
        self.refused = None
        self.seen = None                                          # (stamp, when first seen) of a change that has not settled yet

    def wake(self):
        self.nudge.set()

    def halt(self):
        self.done = True
        self.nudge.set()

    def interval(self):
        if not self.open:
            return menubar.POLL_CLOSED
        return menubar.POLL_BUSY if self.hurry else menubar.POLL_OPEN

    def new_code_ready(self, now):
        """True once, when mcctl changed on disk, has stayed the same for SETTLE seconds (a burst of saves restarts the icon once, not
        once per file), AND the new code imports (a second Python checks, on this side thread). A change that does not import yet
        (half saved) is left alone and looked at again in RECHECK seconds; the stamp stays old until it is fine.
        Never while the development hold is on (`mc agent hold on`): the icon keeps running what it has, like the agent."""
        if agent.hold_since() is not None:
            self.seen = None                                      # after the hold the quiet period starts again
            return False
        stamp = agent.code_stamp()
        if stamp == self.stamp:
            self.seen = None
            return False
        if self.seen is None or self.seen[0] != stamp:            # a new change (or still changing): start the quiet period again
            self.seen = (stamp, now)
            return False
        if now - self.seen[1] < self.SETTLE or now < self.recheck_at:
            return False
        trouble = menubar.import_problem()
        if trouble:
            self.recheck_at = now + self.RECHECK
            if self.refused != (stamp, trouble):
                self.refused = (stamp, trouble)
                print(f"menubar: mcctl changed but does not import yet ({trouble}); keeping the running code", flush=True)
            return False
        self.stamp = stamp                                        # asked once: if the restart fails the old code simply carries on
        return True

    def step(self, now=None):
        """One pass. Returns False when this thread is finished (the icon is leaving), True otherwise, whatever went wrong."""
        now = time.monotonic() if now is None else now
        try:
            snap = self.collector.snapshot()
        except Exception as e:                                    # noqa: BLE001 - keep the icon alive through one bad sample
            problem("poll", e)
            snap = None
        if snap is not None:
            try:
                living = menubar.alive(snap)
                stays = self.stay or snap.prefs.get("menubar_stay", True)
                if living or stays or self.open:                  # switching "stay" off starts the countdown, not ends it
                    self.last_alive = now
                AppHelper.callAfter(self.owner.deliver, snap)
                if (not stays and not living and now >= menubar.quit_at(self.last_alive, self.started)
                        and agent.hold_since() is None):          # held: a later start would bring the new code
                    AppHelper.callAfter(self.owner.quit)
                    return False
            except Exception as e:                                # noqa: BLE001
                problem("deliver", e)
        try:
            menubar.beat()                                        # the agent reads this to tell a crash from a goodbye
            if self.new_code_ready(now):                          # mcctl changed on disk: run the new code
                AppHelper.callAfter(self.owner.reexec)
        except Exception as e:                                    # noqa: BLE001
            problem("reload", e)
        return True

    def run(self):
        while not self.done:
            if not self.step():
                return
            self.nudge.wait(self.interval())
            self.nudge.clear()


class McController(NSObject):
    snap = pg.Snapshot()
    page = "overview"
    sub = "play"                 # which part of the Settings tab is open
    more = "world"               # ... and of the More tab
    server = None                # the world the pages are about
    list_open = False            # the list of worlds is showing instead of a page
    top = 0                      # the first world shown in that list
    start = 0                    # the first player shown on the Players tab
    pending = None               # {world: pg.Pending}: what was asked for and how it went
    tokens = 0
    focus = None                 # (band, x, y) of the region the keyboard is on
    luck = None                  # rolled each time the popover opens: whether a cat shows up on an empty page
    monitor = None               # the global mouse monitor that closes the popover on a click anywhere else
    closed_at = 0.0
    fallback = False             # the icon was never drawn: show the letters MC so there is something to find
    restarted = False            # this icon exec'd itself into new code: check that it can still be seen
    poller = None

    @objc.python_method
    def setup(self, lock, stay, restarted=False):
        self.lock, self.stay, self.restarted = lock, stay, restarted
        self.last_icon = None
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(      # switching to another app closes it too
            self, "appResigned:", AppKit.NSApplicationDidResignActiveNotification, None)
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(-1.0)          # NSVariableStatusItemLength
        button = self.item.button()
        button.setTarget_(self)
        button.setAction_("toggle:")
        button.sendActionOn_(AppKit.NSEventMaskLeftMouseUp | AppKit.NSEventMaskRightMouseUp)
        button.setImage_(cube_image("off"))
        self.build_popover()
        self.build_menu()
        self.collector = menubar.Collector()
        self.poller = Poller(self, self.collector, stay)
        self.poller.start()
        self.log_position()
        AppHelper.callLater(1.5, self.check_visible)               # the position settles once the menu bar has laid out

    @objc.python_method
    def log_position(self):
        """One line in logs/menubar.log saying where the icon is: the answer to "where is it?" (`mc menubar status` shows it)."""
        try:
            window = self.item.button().window()
            frame, screen = window.frame(), window.screen().frame()
            print(f"menubar: status item visible={bool(self.item.isVisible())} window_visible={bool(window.isVisible())} "
                  f"x={frame.origin.x:.0f} y={frame.origin.y:.0f} w={frame.size.width:.0f} h={frame.size.height:.0f} "
                  f"screen_w={screen.size.width:.0f} drawn={DRAW['ok']} draw_errors={DRAW['failed']} pid={os.getpid()}"
                  + self.notch_note(window, frame), flush=True)
        except Exception as e:                                     # noqa: BLE001 - a diagnostic must never take the icon down
            print(f"menubar: could not read the icon's position: {e!r}", flush=True)

    @objc.python_method
    def notch_note(self, window, frame):
        """" notch_right=<x> behind_notch=<yes|no>" on a Mac with a camera housing in the menu bar: the right of the notch is where the
        icons live, and an icon whose x is left of that is hidden behind it. "" where there is none (or macOS can't say)."""
        try:
            area = window.screen().auxiliaryTopRightArea()
            if area.size.width <= 0:
                return ""
            return f" notch_right={area.origin.x:.0f} behind_notch={'yes' if frame.origin.x < area.origin.x else 'no'}"
        except Exception:                                          # noqa: BLE001 - older macOS, or a stand-in: the rest of the line still stands
            return ""

    @objc.python_method
    def behind_notch(self):
        try:
            window = self.item.button().window()
            return "behind_notch=yes" in self.notch_note(window, window.frame())
        except Exception:                                          # noqa: BLE001 - no window to ask: nothing to act on
            return False

    @objc.python_method
    def check_visible(self):
        """A second look at where the icon is. If AppKit never drew it, put the letters MC in the bar: something to find, and the
        log line says which it is (drawn=0: never displayed, hidden or clipped; draw_errors>0: the drawing code failed)."""
        with guard("visibility check"):
            self.log_position()
            if DRAW["ok"] == 0:
                self.fallback = True
                button = self.item.button()
                button.setTitle_("MC")
                button.setImagePosition_(AppKit.NSImageLeft)
                print("menubar: the icon was never drawn; showing the letters MC instead", flush=True)
            if self.restarted and self.behind_notch():
                AppHelper.callLater(4.0, self.check_behind_notch)      # the menu bar may still be laying out: look once more

    @objc.python_method
    def check_behind_notch(self):
        """Still behind the notch after restarting into new code: a brand new process gets a proper place. Once only."""
        with guard("notch check"):
            if not self.behind_notch():
                return
            print("menubar: behind the notch after restarting itself; starting fresh once", flush=True)
            lock = menubar.start_fresh(self.lock, self.stay)
            if lock is None:
                self.poller.halt()
                NSApplication.sharedApplication().terminate_(None)     # no goodbye: the new icon owns the state file
            else:
                self.lock = lock

    # ----- building -----
    @objc.python_method
    def build_popover(self):
        self.pending = {}
        root = self.root = McRoot.alloc().initWithFrame_(NSMakeRect(0, 0, pg.POP_W, pg.POP_H))
        root.owner = self
        self.header = McHeader.alloc().initWithFrame_(NSMakeRect(0, 0, pg.POP_W, pg.PAGE_Y))
        self.pageview = McPage.alloc().initWithFrame_(NSMakeRect(pg.PAGE_X, pg.PAGE_Y, pg.PAGE_W, pg.PAGE_H))
        self.footer = McFooter.alloc().initWithFrame_(NSMakeRect(0, pg.FOOT_Y, pg.POP_W, pg.FOOT_H))
        self.page_covers_tabs = False
        follow = (AppKit.NSTrackingMouseMoved | AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveAlways
                  | AppKit.NSTrackingInVisibleRect)                     # hover works while another app is in front, too
        for view in (self.header, self.pageview, self.footer):
            view.owner = self
            view.addTrackingArea_(NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(NSZeroRect, follow, view, None))
            root.addSubview_(view)

        controller = NSViewController.alloc().init()
        controller.setView_(root)
        self.popover = NSPopover.alloc().init()
        self.popover.setBehavior_(AppKit.NSPopoverBehaviorTransient)        # a click anywhere else closes it
        self.popover.setContentViewController_(controller)
        self.popover.setContentSize_((pg.POP_W, pg.POP_H))
        self.popover.setDelegate_(self)

    @objc.python_method
    def build_menu(self):
        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def add(title, selector, key=""):
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key)
            item.setTarget_(self)
            menu.addItem_(item)
            return item
        add("Open Dashboard in Terminal", "menuDashboard:")
        self.portal_item = add("Open mc serv", "menuPortal:")
        menu.addItem_(NSMenuItem.separatorItem())
        self.count_item = add("Show Player Count in Menu Bar", "menuCount:")
        self.stay_item = add("Keep Icon When Nothing Runs", "menuStay:")
        menu.addItem_(NSMenuItem.separatorItem())
        add("Quit Menu Bar Icon", "menuQuit:", "q")
        self.menu = menu

    # ----- showing -----
    @objc.python_method
    def deliver(self, snap):
        with guard("update"):
            self.snap = snap
            self.render()

    @objc.python_method
    def settle(self):
        """Look at what was asked for against what the worlds are doing now."""
        now = time.monotonic()
        for world, p in list((self.pending or {}).items()):
            after = pg.settle(p, self.snap.row(world), now)
            if after is None:
                del self.pending[world]
            else:
                self.pending[world] = after
        if self.poller is not None:
            self.poller.hurry = pg.in_motion(self.snap, self.pending)

    @objc.python_method
    def render(self):
        snap = self.snap
        self.settle()
        if self.fallback and DRAW["ok"]:                           # it was only slow to appear: the real icon is there now
            self.fallback, self.last_icon = False, None
        count = pg.bar_title(snap, snap.prefs.get("menubar_count", True))
        lv = pg.level(snap, self.pending)
        if (lv, count) != self.last_icon:
            self.last_icon = (lv, count)
            button = self.item.button()
            button.setImage_(cube_image(lv))
            if count:
                button.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
                    " " + count, {AppKit.NSFontAttributeName: font(TEXT, AppKit.NSFontWeightMedium, digits=True)}))
                button.setImagePosition_(AppKit.NSImageLeft)
            elif self.fallback:
                button.setTitle_("MC")
                button.setImagePosition_(AppKit.NSImageLeft)
            else:
                button.setTitle_("")
                button.setImagePosition_(AppKit.NSImageOnly)
        self.item.button().setToolTip_(pg.tooltip(snap))
        self.item.button().setAccessibilityLabel_(pg.tooltip(snap))
        if self.popover.isShown():
            self.render_popover()

    @objc.python_method
    def render_popover(self):
        snap = self.snap
        chosen = pg.pick(snap, self.server)
        self.server = chosen.name if chosen else None
        head = self.header
        head.world, head.word, head.lv = pg.picker(snap, self.server, self.pending)
        head.page, head.list_open = self.page, self.list_open
        head.listed = pg.header_regions(snap, self.page, self.server, self.pending, self.list_open)
        head.refresh()
        if self.page_covers_tabs != self.list_open:                 # the list of worlds is taller: it covers the tabs too
            self.page_covers_tabs = self.list_open
            y, h = (pg.LIST_Y, pg.LIST_H) if self.list_open else (pg.PAGE_Y, pg.PAGE_H)
            self.pageview.setFrame_(NSMakeRect(pg.PAGE_X, y, pg.PAGE_W, h))
        with guard("page"):                                        # a page that cannot be built leaves the last one: Quit still works
            if self.list_open:
                self.top = pg.world_top(len(snap.rows), self.top)
                blocks = pg.worlds_page(snap, self.server, self.pending, self.top, self.luck)
                height = pg.LIST_H
            else:
                sub = self.sub if self.page == "settings" else self.more
                blocks = pg.build_page(self.page, snap, self.server, self.luck, sub, self.pending, self.start)
                height = pg.PAGE_H
            placed, _ = pg.layout(blocks, height=height)
            self.pageview.show(placed)
        self.footer.server = self.server or ""
        self.footer.portal = snap.portal
        self.footer.refresh()

    @objc.python_method
    def show_popover(self):
        _tinted.clear()                                            # symbols resolve their colours again for the current light/dark mode
        self.luck = random.random() if cat.wanted() else None      # `mc cat off` and MC_NO_CAT=1 keep the cats away here too
        self.list_open, self.focus, self.start = False, None, 0
        with guard("render"):
            self.settle()
            self.render_popover()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        button = self.item.button()
        self.popover.showRelativeToRect_ofView_preferredEdge_(button.bounds(), button, AppKit.NSMinYEdge)
        button.highlight_(True)
        window = self.popover.contentViewController().view().window()
        if window is not None:
            window.makeKeyWindow()
            window.makeFirstResponder_(self.root)                  # the arrow keys, Return and Esc
        self.poller.open = True
        if self.collector is not None:
            self.collector.refresh_soon()
        self.poller.wake()                                         # a fresh look the moment it opens
        if self.monitor is None:                                   # a click in any other app, on the desktop or on another menu bar item
            clicks = AppKit.NSEventMaskLeftMouseDown | AppKit.NSEventMaskRightMouseDown | AppKit.NSEventMaskOtherMouseDown
            self.monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(clicks, lambda event: self.close_popover())

    @objc.python_method
    def close_popover(self):
        if self.popover.isShown():
            self.popover.performClose_(None)

    @objc.python_method
    def show_context_menu(self):
        self.count_item.setState_(1 if self.snap.prefs.get("menubar_count", True) else 0)
        self.stay_item.setState_(1 if self.snap.prefs.get("menubar_stay", True) else 0)
        self.portal_item.setHidden_(not self.snap.portal)
        self.item.setMenu_(self.menu)                              # a status item shows its menu only while it has one
        self.item.button().performClick_(None)
        self.item.setMenu_(None)

    # ----- Objective-C actions -----
    def toggle_(self, sender):
        with guard("icon click"):
            event = NSApplication.sharedApplication().currentEvent()
            secondary = event is not None and (event.type() == AppKit.NSEventTypeRightMouseUp
                                               or event.modifierFlags() & AppKit.NSEventModifierFlagControl)
            if secondary:
                self.show_context_menu()
            elif self.popover.isShown():
                self.popover.performClose_(None)
            elif time.monotonic() - self.closed_at < 0.25:
                pass                                               # this click on the icon is what just closed it: don't open it again
            else:
                self.show_popover()

    def popoverDidClose_(self, note):
        with guard("popover close"):
            self.item.button().highlight_(False)
            self.poller.open = False
            self.closed_at = time.monotonic()
            for view in (self.header, self.pageview, self.footer):
                view.hover = view.pressed = None
            if self.monitor is not None:
                NSEvent.removeMonitor_(self.monitor)
                self.monitor = None

    def appResigned_(self, note):
        with guard("app switch"):
            self.close_popover()

    def menuDashboard_(self, sender):
        with guard("menu"):
            menubar.run_async("dashboard", self.server or "")

    def menuPortal_(self, sender):
        with guard("menu"):
            menubar.run_async("portal", self.snap.portal)

    def menuCount_(self, sender):
        with guard("menu"):
            self.flip("menubar_count")

    def menuStay_(self, sender):
        with guard("menu"):
            self.flip("menubar_stay")

    def menuQuit_(self, sender):
        with guard("menu"):
            self.quit()

    # ----- the keyboard -----
    @objc.python_method
    def bands(self):
        """[(view, its top left corner in the popover)]."""
        return ((self.header, 0, 0), (self.pageview, pg.PAGE_X, pg.LIST_Y if self.list_open else pg.PAGE_Y),
                (self.footer, 0, pg.FOOT_Y))

    @objc.python_method
    def focus_regions(self):
        """[(band name, the region in its view, the same region in popover coordinates)]."""
        return [(view.name, r, pg.Region(r.x + dx, r.y + dy, r.w, r.h, r.action, r.arg))
                for view, dx, dy in self.bands() for r in view.regions()]

    @objc.python_method
    def focused(self):
        return next((item for item in self.focus_regions()
                     if item[1].action and (item[0], round(item[1].x), round(item[1].y)) == self.focus), None) if self.focus else None

    @objc.python_method
    def focused_in(self, band):
        if not self.focus or self.focus[0] != band:
            return None
        found = self.focused()
        return found[1] if found else None

    @objc.python_method
    def set_focus(self, item):
        self.focus = (item[0], round(item[1].x), round(item[1].y)) if item else None
        for view, _, _ in self.bands():
            view.setNeedsDisplay_(True)

    @objc.python_method
    def drop_focus(self):
        if self.focus:
            self.set_focus(None)

    @objc.python_method
    def key(self, code, shift=False):
        """Arrows and Tab move, Return and Space press, Esc closes the list of worlds, then the popover."""
        what = KEYS.get(code)
        if what is None:
            return False
        if what == "escape":
            if self.list_open:
                self.list_open = False
                self.render_popover()
            else:
                self.close_popover()
            return True
        current = self.focused()
        if what == "press":
            if current:
                self.clicked(current[1])
            return True
        if what == "next" and shift:
            what = "prev"
        everything = self.focus_regions()
        target = pg.move_focus([item[2] for item in everything], current[2] if current else None, what)
        self.set_focus(next((item for item in everything if item[2] == target), None))
        return True

    # ----- what a click does -----
    @objc.python_method
    def flip(self, key):
        """A switch on the Menu bar page (or in the right click menu)."""
        self.snap.prefs[key] = menubar.toggle_pref(key)
        if key == "menubar_count":
            self.last_icon = None                                  # the number beside the icon appears or goes at once
        elif key == "cats":
            self.luck = random.random() if cat.wanted() else None
        self.render()

    @objc.python_method
    def scroll(self, step):
        top = pg.world_top(len(self.snap.rows), self.top + step)
        if top != self.top:
            self.top = top
            self.render_popover()

    @objc.python_method
    def begin(self, world, action):
        """Say at once that it was asked for. Returns the token its answer has to carry."""
        self.tokens += 1
        self.pending[world] = pg.Pending(world, action, self.tokens, since=time.monotonic())
        self.render()
        return self.tokens

    @objc.python_method
    def answer(self, world, action, token=0, how="now"):
        """What run_async calls when it is done, on the button's own thread: hop to the main one."""
        def done(message):
            AppHelper.callAfter(self.answered, world, action, token, how, message)
        return done

    @objc.python_method
    def answered(self, world, action, token, how, message):
        with guard("answer"):
            failed = isinstance(message, menubar.Failed)
            p = self.pending.get(world)
            if action == "set":                                    # only a problem or a restart is news, and never over a button at work
                busy = p is not None and p.phase == "working"
                p = pg.Pending(world, action) if (failed or "Restart" in message) and not busy else None
            elif p is not None and p.token != token:
                p = None                                           # something else was asked for since
            if p is not None:
                after = pg.finish(p, str(message), failed, how, time.monotonic())
                if after is None:
                    self.pending.pop(world, None)
                else:
                    self.pending[world] = after
            self.render()
            self.poller.wake()

    @objc.python_method
    def clicked(self, region):
        action, arg = region.action, region.arg
        if action == "copy":
            platform.copy_to_clipboard(arg)
            self.pageview.copied(arg)
        elif action == "page":
            self.page, self.start, self.list_open = arg, 0, False
            self.render_popover()
        elif action == "worlds":                                   # the picker: open or close the list
            self.list_open = not self.list_open
            names = [r.name for r in self.snap.rows]
            if self.list_open and self.server in names:
                self.top = pg.world_top(len(names), names.index(self.server) - pg.WORLDS_SHOWN + 1)
            self.render_popover()
        elif action == "world":                                    # a row of the list, or the banner about another world
            self.server, self.start, self.list_open = arg, 0, False
            self.render_popover()
        elif action == "scroll":
            self.scroll(int(arg) * pg.WORLDS_SHOWN)
        elif action == "players":
            self.start = int(arg)
            self.render_popover()
        elif action == "sub":                                      # a small tab inside Settings or More
            if self.page == "settings":
                self.sub = arg
            else:
                self.more = arg
            self.render_popover()
        elif action == "more":                                     # the banner about Docker or the background helper
            self.page, self.more = "more", arg
            self.render_popover()
        elif action == "dismiss":
            self.pending.pop(arg, None)
            self.render()
        elif action == "set":                                      # a switch or stepper: show it at once, the server confirms
            name, key, value = (arg.split("\t") + ["", ""])[:3]
            row = self.snap.row(name)
            if row is not None and key in row.settings:
                row.settings[key] = value
            self.render_popover()
            menubar.run_async("set", arg, done=self.answer(name, "set"))
        elif action == "toggle":
            self.flip(arg)
        elif action == "address":
            self.edit_address()
        elif action == "quit":
            self.quit()
        elif action in ("dashboard", "portal"):
            menubar.run_async(action, arg)
        else:
            how = "now"
            busy = self.pending.get(arg)
            if action == "invite" and busy is not None and busy.phase == "working":
                menubar.run_async(action, arg)                      # the button at work keeps the line; this one notifies
                return
            if action in ("stop", "restart"):
                choice = self.ask(pg.warning(self.snap.row(arg), action))
                if choice is None:
                    return
                how = choice
            token = self.begin(arg, action)                        # "Starting..." shows before the work begins
            menubar.run_async(action, arg, how, done=self.answer(arg, action, token, how))
            self.poller.wake()

    @objc.python_method
    def ask(self, warning):
        """"now" or "warn" for a stop/restart; None if cancelled. Without players on the server there is nothing to ask."""
        if warning is None:
            return "now"
        title, text, warn_label, now_label = warning
        alert = NSAlert.alloc().init()
        alert.setAlertStyle_(AppKit.NSAlertStyleWarning)
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        for label in (warn_label, now_label, "Cancel"):
            alert.addButtonWithTitle_(label)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        answer = alert.runModal()
        return {AppKit.NSAlertFirstButtonReturn: "warn", AppKit.NSAlertSecondButtonReturn: "now"}.get(answer)

    @objc.python_method
    def edit_address(self):
        """Ask where mc serv is (More, Menu bar)."""
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Where is mc serv?")
        alert.setInformativeText_("An address on this Mac, for example localhost:8080.")
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 260, 24))
        field.setStringValue_(self.snap.portal_address)
        alert.setAccessoryView_(field)
        for label in ("Save", "Cancel"):
            alert.addButtonWithTitle_(label)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if alert.runModal() != AppKit.NSAlertFirstButtonReturn:
            return
        message = menubar.perform("address", str(field.stringValue()))
        if isinstance(message, menubar.Failed):
            self.tell("That address can't be used", str(message))
            return
        self.snap.portal, self.snap.portal_address = "", menubar.portal_address()
        if self.collector is not None:
            self.collector.refresh_soon()
        self.poller.wake()
        self.render()

    @objc.python_method
    def tell(self, title, text):
        alert = NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        alert.runModal()

    # ----- leaving -----
    @objc.python_method
    def quit(self):
        """Leave on purpose (Quit in a menu, or nothing left to show): the state file says so first, or the agent would bring us back."""
        with guard("quit"):
            menubar.mark_exit()
        NSApplication.sharedApplication().terminate_(None)

    @objc.python_method
    def reexec(self):
        """mcctl's code changed (and the Poller has checked that the new code imports): start again on it. The lock goes with the old
        process image and the new one takes it again. If the exec itself fails the old code simply carries on."""
        with guard("restart into new code"):
            print("menubar: mcctl changed; restarting on the new code", flush=True)
            os.execv(sys.executable, [sys.executable, "-m", "mcctl", "menubar", "run", *(["--stay"] if self.stay else [])])


def write_png(view, path):
    """Draw a view the way it appears on screen and write it as a PNG."""
    rect = view.bounds()
    rep = view.bitmapImageRepForCachingDisplayInRect_(rect)
    view.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True)


def preview_window(ctl):
    """Put the popover's content in a window nobody sees (it gives the right scale and light/dark), on a plain background."""
    root = ctl.popover.contentViewController().view()
    ctl.root.backdrop = True
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, pg.POP_W, pg.POP_H), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
    window.setContentView_(root)
    return window, root


LOOKS = (("light", "NSAppearanceNameAqua"), ("dark", "NSAppearanceNameDarkAqua"))
PREVIEW_PAGES = ([("overview", None), ("players", None)] + [("settings", sub) for sub in pg.SERVER_SUBS]
                 + [("more", sub) for sub in pg.MORE_SUBS] + [("worlds", None)])


def preview(out_dir, snap):
    """`mc menubar preview`: draw the icon and every page with the real Cocoa code, light and dark, into PNG files. Returns the
    paths. Nothing is shown on screen and no icon starts: this is how to see what the drawing code really produces."""
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    files = []
    for size in (18.0, 36.0, 128.0):                               # the icon itself, through the same drawing handler the menu bar uses
        for level in ("good", "bad"):
            path = f"{out_dir}/icon-{int(size)}-{level}.png"
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(cube_image(level, True, size).TIFFRepresentation())
            rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(path, True)
            files.append(path)
    ctl = McController.alloc().init()
    ctl.build_popover()
    ctl.snap = snap
    window, root = preview_window(ctl)
    for look, name in LOOKS:
        window.setAppearance_(NSAppearance.appearanceNamed_(getattr(AppKit, name)))
        _tinted.clear()
        for page, sub in PREVIEW_PAGES:
            ctl.list_open = page == "worlds"
            ctl.page = "overview" if ctl.list_open else page
            ctl.sub, ctl.more = (sub or "play") if page == "settings" else "play", (sub or "world") if page == "more" else "world"
            ctl.render_popover()
            path = f"{out_dir}/{page}{'-' + sub if sub else ''}-{look}.png"
            write_png(root, path)
            files.append(path)
    return files


def main(lock, stay, restarted=False):
    print(f"menubar: started pid={os.getpid()} stay={stay} python={sys.executable}", flush=True)
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)      # no Dock icon, no menu bar of its own
    app.setApplicationIconImage_(cube_image("good", dot=False, size=128.0))      # the grass block in alerts instead of Python's rocket
    controller = McController.alloc().init()
    controller.setup(lock, stay, restarted)
    AppHelper.runEventLoop(installInterrupt=True)
