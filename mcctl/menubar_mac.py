"""The menu bar icon's Cocoa side (macOS, PyObjC). It draws what menupages.py describes and passes clicks to menubar.py.

  * the status item: the grass block (menuicon.py) with a status dot, and the number of players beside it
  * click: a popover laid out like a small game menu: the grass block and a one-line headline, a hotbar of square page slots
    (menupages.PAGES), the page's rows in rounded cards (XP-bar gauges, pixel heads, toggle switches), and two wide buttons
  * right click: a small menu (dashboard, player count, quit)

Every helper method on an Objective-C class is marked @objc.python_method; the Objective-C names are the ones with underscores.
A drawing or click handler that throws is logged by PyObjC (logs/menubar.log) and the icon carries on.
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
from AppKit import (NSAlert, NSAppearance, NSApplication, NSAttributedString, NSBezierPath, NSColor, NSCursor, NSEvent, NSFont, NSImage,
                    NSImageSymbolConfiguration, NSMenu, NSMenuItem, NSMutableParagraphStyle, NSPopover, NSStatusBar, NSView,
                    NSViewController, NSWindow)
from Foundation import NSMakePoint, NSMakeRect, NSNotificationCenter, NSObject, NSZeroRect
from PyObjCTools import AppHelper

from . import agent, cat, errlog, menubar, menuicon, platform
from . import menupages as pg

PAD = pg.PAD                      # inside a card: the left and right edge of the text (titles and section labels start there too)
LABEL_W = 100                     # the label column of a row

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
    """A symbol painted in one of NSColor's dynamic colours (template images would draw black)."""
    key = (name, color_name, points)
    if key not in _tinted:
        img = symbol(name)
        if img is not None:
            try:
                size = NSImageSymbolConfiguration.configurationWithPointSize_weight_(points, AppKit.NSFontWeightMedium)
                paint = NSImageSymbolConfiguration.configurationWithPaletteColors_([getattr(NSColor, color_name)()])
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


def paint_cube(size, level, dot):
    """Draw the grass block into the current graphics context, `size` points wide."""
    k = size / menuicon.SIZE
    for face in menuicon.FACES:
        srgb(menuicon.face_color(face)).setFill()
        path_of(menuicon.face_polygon(face), k).fill()
        for poly, rgb in menuicon.texels(face):
            srgb(rgb).setFill()
            path_of(poly, k).fill()
    NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.55).setStroke()
    edge = path_of(menuicon.OUTLINE, k)
    edge.setLineWidth_(0.6 * k)
    edge.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
    edge.stroke()
    if dot:
        cx, cy, r = menuicon.BADGE
        circle = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect((cx - r) * k, (cy - r) * k, 2 * r * k, 2 * r * k))
        level_color(level).setFill()
        circle.fill()
        NSColor.colorWithSRGBRed_green_blue_alpha_(0, 0, 0, 0.45).setStroke()
        circle.setLineWidth_(menuicon.BADGE_RING * k)
        circle.stroke()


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


def draw_button(r, label, symbol_name, down=False, primary=False, enabled=True):
    """A wide rounded button with a glyph and a word, drawn in the region's own rectangle."""
    if primary and enabled:
        fill, color_name = NSColor.systemGreenColor().colorWithAlphaComponent_(0.8 if down else 1.0), "whiteColor"
    else:
        fill, color_name = soft(0.14 if down and enabled else 0.07), "labelColor" if enabled else "tertiaryLabelColor"
    fill_round(r.x, r.y, r.w, r.h, 8, fill)
    if not primary:
        stroke_round(r.x, r.y, r.w, r.h, 8, soft(0.09))
    fnt = font(12, AppKit.NSFontWeightMedium)
    glyph = tinted(symbol_name, color_name)
    word = text_width(label, fnt)
    total = word + (18 if glyph is not None else 0)
    x = r.x + (r.w - total) / 2
    if glyph is not None:
        draw_symbol(glyph, x + 7, r.y + r.h / 2, 14)
    draw_text(label, x + (18 if glyph is not None else 0), r.y, word + 4, r.h, fnt, getattr(NSColor, color_name)())


# ---------- painting the blocks of a page ----------
def paint_section(view, p):
    draw_text(p.block.label.upper(), PAD, p.y + p.h - 20, pg.PAGE_W - PAD, 16, font(10, AppKit.NSFontWeightSemibold),
              NSColor.tertiaryLabelColor(), kern=0.8)


def paint_kv(view, p):
    b = p.block
    flashed = bool(b.copy) and view.flash == b.copy
    shown, fnt = ("Copied" if flashed else b.value), font(12, digits=True)
    label_w = max(LABEL_W, min(text_width(b.label, font(12)) + 12, 150))      # "Operators and bans" must not be cut to "Operators and ..."
    room = pg.PAGE_W - 2 * PAD - label_w
    if b.level and not flashed:
        fill_round(pg.PAGE_W - PAD - min(text_width(shown, fnt), room - 14) - 13, p.y + p.h / 2 - 3.5, 7, 7, 3.5, level_color(b.level))
    draw_text(b.label, PAD, p.y, label_w, p.h, font(12), NSColor.secondaryLabelColor())
    draw_text(shown, PAD + label_w, p.y, room, p.h, fnt, NSColor.controlAccentColor() if flashed else NSColor.labelColor(),
              NSTextAlignmentRight)


XP_SEGMENTS = 24


def paint_bar(view, p):
    """A gauge drawn like the game's experience bar: a row of small blocks, lit from the left."""
    b = p.block
    draw_text(b.label, PAD, p.y + 3, LABEL_W, 18, font(12), NSColor.secondaryLabelColor())
    draw_text(b.value, PAD + LABEL_W, p.y + 3, pg.PAGE_W - 2 * PAD - LABEL_W, 18, font(12, digits=True), NSColor.labelColor(),
              NSTextAlignmentRight)
    gap = 1.5
    seg = (pg.PAGE_W - 2 * PAD - gap * (XP_SEGMENTS - 1)) / XP_SEGMENTS
    lit = min(XP_SEGMENTS, max(1 if b.frac > 0 else 0, round(b.frac * XP_SEGMENTS)))
    color = level_color(b.level)
    for i in range(XP_SEGMENTS):
        fill_round(PAD + i * (seg + gap), p.y + 25, seg, 6, 1, color if i < lit else soft(0.10))


def draw_bars(values, x, y, w, h, color, count=30, gap=1.5):
    """A row of small blocks, one per sample, as tall as the sample: the game's own look for a chart."""
    seg = (w - gap * (count - 1)) / count
    top = max(max(values, default=0), 1e-9)
    shown = list(values)[-count:]
    for i in range(count):
        fill_round(x + i * (seg + gap), y + h - 1.5, seg, 1.5, 0.5, soft(0.10))              # the floor, where there is no sample yet
    for i, v in enumerate(shown):
        height = max(2.0, v / top * h)
        fill_round(x + (count - len(shown) + i) * (seg + gap), y + h - height, seg, height, 1, color)


def paint_hero(view, p):
    """The state in big letters, what the server is, and the last hour of players as a chart."""
    b = p.block
    h = p.h - 8
    fill_round(0, p.y, pg.PAGE_W, h, 8, soft(0.055))
    stroke_round(0, p.y, pg.PAGE_W, h, 8, soft(0.09))
    fill_round(PAD, p.y + 17, 9, 9, 4.5, level_color(b.level))
    big = font(18, AppKit.NSFontWeightSemibold, digits=True)             # even digits: a countdown doesn't make the chart twitch
    chart = pg.hero_chart(text_width(b.label, big)) if b.values else None
    word_room = (chart[0] - pg.HERO_CHART_GAP if chart else pg.PAGE_W - PAD) - (PAD + pg.HERO_DOT)
    draw_text(b.label, PAD + pg.HERO_DOT, p.y + 8, word_room, 26, big, NSColor.labelColor())
    draw_text(b.value, PAD, p.y + 38, 160, 22, font(11), NSColor.secondaryLabelColor())
    if chart:
        x, w, gap = chart
        draw_bars(b.values, x, p.y + 14, w, 26, level_color("good"), gap=gap)
        tag_x = pg.HERO_CHART_X
        draw_text(b.tag, tag_x, p.y + 44, pg.PAGE_W - tag_x - PAD, 14, font(9), NSColor.tertiaryLabelColor(), NSTextAlignmentRight)


def paint_spark(view, p):
    b = p.block
    draw_text(b.label, PAD, p.y + 3, LABEL_W, 16, font(12), NSColor.secondaryLabelColor())
    draw_text(b.value, PAD + LABEL_W, p.y + 3, pg.PAGE_W - 2 * PAD - LABEL_W, 16, font(12, digits=True), NSColor.labelColor(),
              NSTextAlignmentRight)
    draw_bars(b.values, PAD, p.y + 21, pg.PAGE_W - 2 * PAD, 12, level_color(b.level))


def paint_stepper(view, p):
    """[ - ] value [ + ]: the two buttons are the block's regions; a button at its limit is dimmed."""
    b = p.block
    minus, plus = p.regions
    draw_text(b.label, PAD, p.y, minus.x - PAD - 4, p.h, font(12), NSColor.labelColor())
    for button, r in zip(b.buttons, p.regions):
        down = view.pressed == r
        fill_round(r.x, r.y, r.w, r.h, 6, soft(0.14 if down and button.enabled else 0.07))
        glyph = tinted(button.symbol, "labelColor" if button.enabled else "tertiaryLabelColor", 11)
        if glyph is not None:
            draw_symbol(glyph, r.x + r.w / 2, r.y + r.h / 2, 11)
    draw_text(b.value, minus.x + minus.w + 2, p.y, plus.x - minus.x - minus.w - 4, p.h, font(12, AppKit.NSFontWeightMedium, digits=True),
              NSColor.labelColor(), NSTextAlignmentCenter)


def paint_tabs(view, p):
    """Words across the page: the open one is tinted like the open hotbar slot and the chosen chip, the others are bare."""
    accent = NSColor.controlAccentColor()
    for button, r in zip(p.block.buttons, p.regions):
        on, down = button.primary, view.pressed == r
        if on:
            fill_round(r.x, r.y, r.w, r.h, 7, accent.colorWithAlphaComponent_(0.16))
        elif down:
            fill_round(r.x, r.y, r.w, r.h, 7, soft(0.10))
        draw_text(button.label, r.x, r.y, r.w, r.h, font(11, AppKit.NSFontWeightMedium),
                  accent if on else NSColor.secondaryLabelColor(), NSTextAlignmentCenter)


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
    draw_text(b.label, PAD + side + 10, p.y, pg.PAGE_W - 2 * PAD - side - 46, p.h, font(13), NSColor.labelColor())
    if b.tag:
        gold = srgb(menuicon.OP_GOLD)
        fill_round(pg.PAGE_W - PAD - 26, p.y + (p.h - 14) / 2, 26, 14, 3, srgb(menuicon.OP_GOLD, 0.18))
        draw_text(b.tag, pg.PAGE_W - PAD - 26, p.y + (p.h - 14) / 2, 26, 14, font(9, AppKit.NSFontWeightSemibold), gold,
                  NSTextAlignmentCenter)


def paint_event(view, p):
    b = p.block
    draw_text(b.label, PAD, p.y, 40, p.h, font(11, digits=True), NSColor.tertiaryLabelColor())
    if b.level:
        fill_round(56, p.y + p.h / 2 - 3, 6, 6, 3, level_color(b.level))
    draw_text(b.value, 68, p.y, pg.PAGE_W - 68 - PAD, p.h, font(12), NSColor.labelColor())


def paint_more(view, p):
    draw_text(p.block.label, PAD, p.y, pg.PAGE_W - 2 * PAD, p.h, font(11), NSColor.tertiaryLabelColor())


def paint_toggle(view, p):
    b = p.block
    on = b.value == "on"
    draw_text(b.label, PAD, p.y, pg.PAGE_W - 2 * PAD - 44, p.h, font(12), NSColor.labelColor())
    x, y = pg.PAGE_W - PAD - 34, p.y + (p.h - 20) / 2
    fill_round(x, y, 34, 20, 10, NSColor.controlAccentColor() if on else soft(0.22))
    fill_round(x + (16 if on else 2), y + 2, 16, 16, 8, NSColor.whiteColor())


def paint_hint(view, p):
    draw_text(p.block.label, PAD, p.y + 6, pg.PAGE_W - 2 * PAD, p.h - 6, font(11), NSColor.tertiaryLabelColor(), wrap=True)


def paint_note(view, p):
    b = p.block
    draw_text(b.label, 0, p.y + 28, pg.PAGE_W, 22, font(14, AppKit.NSFontWeightSemibold), NSColor.secondaryLabelColor(),
              NSTextAlignmentCenter)
    if b.value:
        draw_text(b.value, 20, p.y + 52, pg.PAGE_W - 40, 34, font(11), NSColor.tertiaryLabelColor(), NSTextAlignmentCenter, wrap=True)


def paint_cat(view, p):
    """The ASCII cat, in a monospaced font, centred as one block (centring each line would bend the art)."""
    astr = attributed(p.block.label, font(11, mono=True), NSColor.tertiaryLabelColor())
    size = astr.size()
    astr.drawInRect_(NSMakeRect((pg.PAGE_W - size.width) / 2, p.y + (p.h - size.height) / 2, size.width + 8, size.height + 2))


def paint_buttons(view, p):
    for button, r in zip(p.block.buttons, p.regions):
        draw_button(r, button.label, button.symbol, view.pressed == r, button.primary, button.enabled)


PAINT = {"section": paint_section, "hero": paint_hero, "kv": paint_kv, "bar": paint_bar, "spark": paint_spark,
         "stepper": paint_stepper, "player": paint_player, "event": paint_event, "more": paint_more, "toggle": paint_toggle,
         "tabs": paint_tabs, "hint": paint_hint, "note": paint_note, "cat": paint_cat, "buttons": paint_buttons}


# ---------- views ----------
class McFlipped(NSView):
    """A plain container whose y axis points down, like the layout in menupages."""

    def isFlipped(self):
        return True


class McClickable(NSView):
    """A view whose clickable regions come from menupages. Clicks are resolved with pg.hit_regions(), so the rule is tested
    without a screen. A region with no action (a disabled button) still swallows the click."""
    pressed = None
    owner = None
    flash = None                 # the text just copied (its row says "Copied" for a moment)

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, event):
        return True

    @objc.python_method
    def regions(self):
        return ()

    @objc.python_method
    def region_at(self, event):
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        return pg.hit_regions(self.regions(), point.x, point.y)

    def mouseDown_(self, event):
        with guard("click"):
            region = self.region_at(event)
            self.pressed = region if region and region.action else None
            self.setNeedsDisplay_(True)

    def mouseUp_(self, event):
        with guard("click"):
            region, was = self.region_at(event), self.pressed
            self.pressed = None
            self.setNeedsDisplay_(True)
            if region and region.action and region == was and self.owner is not None:
                self.owner.clicked(region)

    def resetCursorRects(self):
        with guard("cursor"):
            for r in self.regions():
                if r.action:
                    self.addCursorRect_cursor_(NSMakeRect(r.x, r.y, r.w, r.h), NSCursor.pointingHandCursor())

    @objc.python_method
    def refresh(self):
        self.setNeedsDisplay_(True)
        if self.window() is not None:
            self.window().invalidateCursorRectsForView_(self)


class McHeader(McClickable):
    """The grass block with a one-line headline, the server chips (two or more servers), the hotbar of page slots, and the page's
    title. Quiet on purpose: only what is lit (the open page, the chosen server) is tinted; the rest is bare icons and words."""
    headline = ""
    lv = "off"
    page = "overview"
    chips = ()                   # menupages.Chip: one per server, the selected one lit (empty with a single server)
    status = None                # (word, level) of the selected server, on the right of the title row (with several servers only)
    geo = pg.FRAME               # where the bands sit (not "frame": that is an NSView method)

    @objc.python_method
    def regions(self):
        return (*pg.hotbar(self.geo), *(c.region for c in self.chips))

    def drawRect_(self, rect):
        with guard("draw"):
            f, accent = self.geo, NSColor.controlAccentColor()
            draw_image(cube_image(self.lv, True, float(pg.LOGO)), pg.PAGE_X, f.head_y + (pg.HEAD_H - pg.LOGO) / 2, pg.LOGO, pg.LOGO)
            left = pg.PAGE_X + pg.LOGO + 10
            draw_text(self.headline, left, f.head_y, pg.POP_W - pg.PAGE_X - left, pg.HEAD_H, font(13, AppKit.NSFontWeightMedium),
                      level_color(self.lv) if self.lv in ("warn", "bad") else NSColor.labelColor())
            for chip in self.chips:                                  # one per server: a dot for its state, its name
                r = chip.region
                if chip.on:
                    fill_round(r.x, r.y, r.w, r.h, 7, accent.colorWithAlphaComponent_(0.16))
                elif self.pressed == r or not chip.level:           # the "+N" chip has no dot: a faint pill says it can be pressed
                    fill_round(r.x, r.y, r.w, r.h, 7, soft(0.10 if self.pressed == r else 0.06))
                if chip.level:
                    fill_round(r.x + 9, r.y + r.h / 2 - 3.5, 7, 7, 3.5, level_color(chip.level))
                dotted = bool(chip.level)
                draw_text(chip.label, r.x + (22 if dotted else 0), r.y, r.w - (30 if dotted else 0), r.h,
                          font(12, AppKit.NSFontWeightMedium), accent if chip.on else NSColor.secondaryLabelColor(),
                          NSTextAlignmentLeft if dotted else NSTextAlignmentCenter)
            for r in pg.hotbar(f):                                   # the hotbar: the open page's slot is lit, the others are bare icons
                on = r.arg == self.page
                if on:
                    fill_round(r.x, r.y, r.w, r.h, 7, accent.colorWithAlphaComponent_(0.16))
                elif self.pressed == r:
                    fill_round(r.x, r.y, r.w, r.h, 7, soft(0.10))
                glyph = tinted(pg.PAGE_SYMBOLS[r.arg], "controlAccentColor" if on else "secondaryLabelColor", 15)
                if glyph is not None:
                    draw_symbol(glyph, r.x + r.w / 2, r.y + r.h / 2, 16)
            draw_text(pg.PAGE_TITLES[self.page], pg.PAGE_X + PAD, f.label_y, 160, pg.LABEL_H, font(12, AppKit.NSFontWeightSemibold),
                      NSColor.secondaryLabelColor())
            if self.status:
                word, level = self.status
                fnt = font(11, AppKit.NSFontWeightMedium)
                right = pg.POP_W - pg.PAGE_X - PAD
                width = min(text_width(word, fnt), 130)
                draw_text(word, right - width, f.label_y, width + 2, pg.LABEL_H, fnt, NSColor.secondaryLabelColor(), NSTextAlignmentRight)
                fill_round(right - width - 12, f.label_y + (pg.LABEL_H - 7) / 2, 7, 7, 3.5, level_color(level))


class McPage(McClickable):
    """One page of blocks, in cards."""
    placed = ()

    @objc.python_method
    def regions(self):
        return [r for p in self.placed for r in p.regions]

    def drawRect_(self, rect):
        with guard("draw"):
            for y, h, lines in pg.cards(self.placed):
                fill_round(0, y, pg.PAGE_W, h, 8, soft(0.055))
                stroke_round(0, y, pg.PAGE_W, h, 8, soft(0.09))
                for line in lines:
                    soft(0.07).setFill()
                    NSBezierPath.fillRect_(NSMakeRect(PAD, line, pg.PAGE_W - 2 * PAD, 1))
        for p in self.placed:                                      # one block that cannot be painted must not blank the others
            with guard("draw"):
                PAINT[p.block.kind](self, p)

    @objc.python_method
    def show(self, placed):
        self.placed = placed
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
    """A hairline and two quiet text actions: Open Dashboard on the left, Quit on the right (their words level with the cards' text)."""
    server = ""

    @objc.python_method
    def regions(self):
        return pg.footer(self.server)

    def drawRect_(self, rect):
        with guard("draw"):
            soft(0.09).setFill()
            NSBezierPath.fillRect_(NSMakeRect(pg.PAGE_X, 0, pg.PAGE_W, 1))
            for label, r, align in zip(pg.FOOTER_LABELS, self.regions(), (NSTextAlignmentLeft, NSTextAlignmentRight)):
                if self.pressed == r:
                    fill_round(r.x, r.y + 3, r.w, r.h - 6, 7, soft(0.10))
                draw_text(label, r.x + PAD, r.y + 1, r.w - 2 * PAD, r.h - 2, font(12), NSColor.secondaryLabelColor(), align)


# ---------- the controller ----------
class Poller(threading.Thread):
    """Asks the Collector for a snapshot every few seconds (faster while the popover is open) and hands it to the main thread.
    Also decides when the icon leaves (no server left) and when the code changed under it (restart itself).

    Nothing in a pass may end this thread: a frozen icon that neither updates nor leaves is worse than a noisy log. Whatever goes
    wrong is logged once (problem()) and the next pass tries again."""
    RECHECK = 30           # seconds between "does the new code import yet?" checks while it does not
    SETTLE = 10            # the source must have stayed the same this long before the icon restarts into it

    def __init__(self, owner, collector, stay):
        super().__init__(daemon=True, name="menubar-poll")
        self.owner, self.collector, self.stay = owner, collector, stay
        self.nudge = threading.Event()
        self.open = False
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

    def new_code_ready(self, now):
        """True once, when mcctl changed on disk, has stayed the same for SETTLE seconds (a burst of saves restarts the icon once, not
        once per file), AND the new code imports (a second Python checks, on this side thread). A change that does not import yet
        (half saved) is left alone and looked at again in RECHECK seconds; the stamp stays old until it is fine."""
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
                if living:
                    self.last_alive = now
                AppHelper.callAfter(self.owner.deliver, snap)
                if not self.stay and not living and now >= menubar.quit_at(self.last_alive, self.started):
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
            self.nudge.wait(menubar.POLL_OPEN if self.open else menubar.POLL_CLOSED)
            self.nudge.clear()


class McController(NSObject):
    snap = pg.Snapshot()
    page = "overview"
    sub = "play"                 # which part of the Server settings page is open
    server = None
    luck = None                  # rolled each time the popover opens: whether a cat shows up in an empty corner
    monitor = None               # the global mouse monitor that closes the popover on a click anywhere else
    closed_at = 0.0
    fallback = False             # the icon was never drawn: show the letters MC so there is something to find
    geo = pg.FRAME               # the popover's bands for one server or several, chosen each time it opens

    @objc.python_method
    def setup(self, lock, stay):
        self.lock, self.stay = lock, stay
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

    # ----- building -----
    @objc.python_method
    def build_popover(self):
        f = self.geo = pg.FRAME
        root = self.root = McFlipped.alloc().initWithFrame_(NSMakeRect(0, 0, pg.POP_W, f.height))
        self.header = McHeader.alloc().initWithFrame_(NSMakeRect(0, 0, pg.POP_W, f.page_y))
        self.pageview = McPage.alloc().initWithFrame_(NSMakeRect(pg.PAGE_X, f.page_y, pg.PAGE_W, pg.PAGE_H))
        self.footer = McFooter.alloc().initWithFrame_(NSMakeRect(0, f.foot_y, pg.POP_W, pg.FOOT_H))
        for view in (self.header, self.pageview, self.footer):
            view.owner = self
            root.addSubview_(view)

        controller = NSViewController.alloc().init()
        controller.setView_(root)
        self.popover = NSPopover.alloc().init()
        self.popover.setBehavior_(AppKit.NSPopoverBehaviorTransient)        # a click anywhere else closes it
        self.popover.setContentViewController_(controller)
        self.popover.setContentSize_((pg.POP_W, f.height))
        self.popover.setDelegate_(self)

    @objc.python_method
    def set_geo(self, f):
        """Lay the popover out for one server (no chip row) or several. Only ever while it is closed: a popover that changes size
        under the pointer is unsettling, and the chip row is rarely needed or dropped while one is looking."""
        if f == self.geo:
            return
        self.geo = self.header.geo = f
        self.root.setFrameSize_((pg.POP_W, f.height))
        self.header.setFrame_(NSMakeRect(0, 0, pg.POP_W, f.page_y))
        self.pageview.setFrame_(NSMakeRect(pg.PAGE_X, f.page_y, pg.PAGE_W, pg.PAGE_H))
        self.footer.setFrame_(NSMakeRect(0, f.foot_y, pg.POP_W, pg.FOOT_H))
        self.popover.setContentSize_((pg.POP_W, f.height))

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
        self.count_item = add("Show Player Count in Menu Bar", "menuCount:")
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
    def render(self):
        snap = self.snap
        if self.fallback and DRAW["ok"]:                           # it was only slow to appear: the real icon is there now
            self.fallback, self.last_icon = False, None
        count = pg.bar_title(snap, snap.prefs.get("menubar_count", True))
        lv = pg.level(snap)
        if (lv, count) != self.last_icon:
            self.last_icon = (lv, count)
            button = self.item.button()
            button.setImage_(cube_image(lv))
            if count:
                button.setAttributedTitle_(NSAttributedString.alloc().initWithString_attributes_(
                    " " + count, {AppKit.NSFontAttributeName: font(12, AppKit.NSFontWeightMedium, digits=True)}))
                button.setImagePosition_(AppKit.NSImageLeft)
            elif self.fallback:
                button.setTitle_("MC")
                button.setImagePosition_(AppKit.NSImageLeft)
            else:
                button.setTitle_("")
                button.setImagePosition_(AppKit.NSImageOnly)
            button.setToolTip_(pg.tooltip(snap))
            button.setAccessibilityLabel_(pg.tooltip(snap))
        if self.popover.isShown():
            self.render_popover()

    @objc.python_method
    def render_popover(self):
        snap = self.snap
        chosen = pg.pick(snap, self.server)
        self.server = chosen.name if chosen else None
        self.header.headline, self.header.lv = pg.headline(snap)
        self.header.page = self.page
        several = self.geo.multi                                   # no chip row (and no status word: the headline says it) for one server
        self.header.chips = pg.server_chips(snap.rows, self.server, self.geo) if several else ()
        self.header.status = (pg.state_word(chosen), pg.row_level(chosen)) if chosen and several else None
        self.header.refresh()
        self.footer.server = self.server or ""
        self.footer.refresh()
        with guard("page"):                                        # a page that cannot be built leaves the last one: Quit still works
            placed, _ = pg.layout(pg.build_page(self.page, snap, self.server, self.luck, self.sub))
            self.pageview.show(placed)

    @objc.python_method
    def show_popover(self):
        _tinted.clear()                                            # symbols resolve their colours again for the current light/dark mode
        self.luck = random.random() if cat.wanted() else None      # `mc cat off` and MC_NO_CAT=1 keep the cats away here too
        with guard("layout"):                                      # whatever goes wrong while preparing, the popover still opens
            self.set_geo(pg.frame(len(self.snap.rows) > 1))
        with guard("render"):
            self.render_popover()
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        button = self.item.button()
        self.popover.showRelativeToRect_ofView_preferredEdge_(button.bounds(), button, AppKit.NSMinYEdge)
        button.highlight_(True)
        window = self.popover.contentViewController().view().window()
        if window is not None:
            window.makeKeyWindow()
        self.poller.open = True
        self.poller.wake()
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
            if self.monitor is not None:
                NSEvent.removeMonitor_(self.monitor)
                self.monitor = None

    def appResigned_(self, note):
        with guard("app switch"):
            self.close_popover()

    def menuDashboard_(self, sender):
        with guard("menu"):
            menubar.run_async("dashboard", self.server or "")

    def menuCount_(self, sender):
        with guard("menu"):
            self.flip("menubar_count")

    def menuQuit_(self, sender):
        with guard("menu"):
            self.quit()

    # ----- what a click does -----
    @objc.python_method
    def flip(self, key):
        """A toggle on the Settings page (or in the right click menu)."""
        self.snap.prefs[key] = menubar.toggle_pref(key)
        if key == "menubar_count":
            self.last_icon = None                                  # the number beside the icon appears or goes at once
        elif key == "cats":
            self.luck = random.random() if cat.wanted() else None
        self.render()
        if self.popover.isShown():
            self.render_popover()

    @objc.python_method
    def clicked(self, region):
        action = region.action
        if action == "copy":
            platform.copy_to_clipboard(region.arg)
            self.pageview.copied(region.arg)
        elif action == "page":
            self.page = region.arg
            self.render_popover()
        elif action == "server":                                   # a chip: the pages are about this server now
            self.server = region.arg
            self.render_popover()
        elif action == "sub":                                      # a tab of the Server settings page
            self.sub = region.arg
            self.render_popover()
        elif action == "set":                                      # a switch or stepper there: show it at once, the server confirms
            name, key, value = (region.arg.split("\t") + ["", ""])[:3]
            row = self.snap.row(name)
            if row is not None and key in row.settings:
                row.settings[key] = value
            self.render_popover()
            menubar.run_async("set", region.arg, done=lambda message: self.poller.wake())
        elif action == "toggle":
            self.flip(region.arg)
        elif action == "quit":
            self.quit()
        else:
            how = "now"
            if action in ("stop", "restart"):
                choice = self.ask(pg.warning(self.snap.row(region.arg), action))
                if choice is None:
                    return
                how = choice
            menubar.run_async(action, region.arg, how, done=lambda message: self.poller.wake())
            AppHelper.callLater(1.0, self.poller.wake)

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
    ctl.set_geo(pg.frame(len(snap.rows) > 1))                                                    # as it would open: with chips for several servers
    root = ctl.popover.contentViewController().view()
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(                       # a window nobody sees gives the right scale
        NSMakeRect(0, 0, pg.POP_W, ctl.geo.height), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
    window.setContentView_(root)
    pages = [(page, None) for page in pg.PAGES if page != "server"] + [("server", sub) for sub in pg.SERVER_SUBS]
    for look, name in (("light", AppKit.NSAppearanceNameAqua), ("dark", AppKit.NSAppearanceNameDarkAqua)):
        window.setAppearance_(NSAppearance.appearanceNamed_(name))
        for page, sub in pages:
            ctl.page, ctl.sub = page, sub or "play"
            ctl.render_popover()
            path = f"{out_dir}/{page}{'-' + sub if sub else ''}-{look}.png"
            write_png(root, path)
            files.append(path)
    return files


def main(lock, stay):
    print(f"menubar: started pid={os.getpid()} stay={stay} python={sys.executable}", flush=True)
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)      # no Dock icon, no menu bar of its own
    app.setApplicationIconImage_(cube_image("good", dot=False, size=128.0))      # the grass block in alerts instead of Python's rocket
    controller = McController.alloc().init()
    controller.setup(lock, stay)
    AppHelper.runEventLoop(installInterrupt=True)
