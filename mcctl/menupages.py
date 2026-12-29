"""What the menu bar popover says: status words, the pages, and where everything sits. Pure (no AppKit, no calls into a server;
only the event log is read for the Activity page), so every sentence, click target, key press and spoken label is tested here and
`menubar_mac.py` only paints what it is given.

The popover, top to bottom: the world picker (name and status; it opens a list of all worlds, each with Start or Stop), four named
tabs (Overview, Players, Settings, More), the page, and a footer. A page is a list of Blocks. `layout()` turns them into rows with a
y position and the clickable regions, `hit_regions()` finds the region under a point, `move_focus()` walks them with the arrow keys.
Addresses shown anywhere come from `Row.addresses`, which `menubar.Collector` fills from `network.display_address`.
"""
import math
import textwrap
import time
from dataclasses import dataclass, field, replace

from . import cat, events, settings_schema
from .resources import fmt_uptime

TABS = ("overview", "players", "settings", "more")
PAGES = TABS
TAB_TITLES = {"overview": "Overview", "players": "Players", "settings": "Settings", "more": "More"}
MORE_SUBS = ("world", "mac", "internet", "activity", "menubar")
MORE_TITLES = {"world": "World", "mac": "Mac", "internet": "Internet", "activity": "Activity", "menubar": "Menu bar"}

# The popover, in points; y grows downwards. Its size never changes: the list of worlds covers the tabs and the page.
POP_W = 380
PAGE_X = 16
PAGE_W = POP_W - 2 * PAGE_X
PAD = 12                                  # inside a card: the left and right edge of the text
PICKER_Y, PICKER_H = 12, 44
TABS_Y, TABS_H = PICKER_Y + PICKER_H + 8, 32
PAGE_Y = TABS_Y + TABS_H + 8
PAGE_H = 384
FOOT_Y, FOOT_H = PAGE_Y + PAGE_H + 8, 32
POP_H = FOOT_Y + FOOT_H + 8
LIST_Y, LIST_H = TABS_Y, PAGE_Y + PAGE_H - TABS_Y
MIN_HIT = 28                              # nothing that can be clicked is lower (or narrower) than this

RANK = {"off": 0, "good": 1, "busy": 2, "warn": 3, "bad": 4}
LAG_TPS = 15.0            # below this the server is lagging; a 20 TPS server spends 50 ms or less per tick
TICK_BUDGET_MS = 50.0
BUSY_CPU = 85.0


# ---------- what the collector hands over ----------
@dataclass
class Row:
    """One server, as far as the popover cares."""
    name: str
    state: str = "stopped"                   # running | starting | stopped | crashed
    label: str = ""                          # "26.3 Fabric"
    port: int = 0
    players: list = field(default_factory=list)
    ops: list = field(default_factory=list)
    max_players: int | None = None
    tps: float | None = None
    mspt: float | None = None
    cpu: float | None = None                 # percent of the whole Mac
    ram_gb: float | None = None
    ram_max_gb: int | None = None
    uptime_s: float | None = None
    busy: str | None = None                  # what holds the server's operation lock: "backing up", "stopping" ...
    countdown: str | None = None             # "restart" | "stop" while a countdown runs
    countdown_left: float | None = None
    last_backup: float | None = None         # seconds since the newest backup
    backups: int = 0
    whitelist: str = ""                      # "off" | "on, 4 players"
    ops_count: int = 0
    banned_count: int = 0
    settings: dict = field(default_factory=dict)    # {key: value} of the settings the Settings tab edits (strings, as settings_schema reads them)
    addresses: list = field(default_factory=list)   # [(label, text)] straight from network.display_address, nothing else
    mcserve: bool = False                    # mc serv (the web portal) runs this world: mc may look, but not stop or change it


DEFAULT_PREFS = {"menubar_count": True, "menubar": True, "menubar_stay": True, "cats": True}
PORTAL_DEFAULT = "http://localhost:8080"


@dataclass
class Snapshot:
    rows: list = field(default_factory=list)
    net: dict = field(default_factory=dict)
    system: object = None                    # resources.SystemStats
    agent: str | None = None                 # ok | down | missing | None (not asked yet)
    wanted_vpn: bool = False                 # the user asked for internet play to be up (setting vpn_desired)
    taken: float = 0.0
    prefs: dict = field(default_factory=lambda: dict(DEFAULT_PREFS))     # the settings the Menu bar page switches
    history: dict = field(default_factory=dict)      # the last hour: {"cpu": [...], "ram": [...], "servers": {name: {"players": [...], "mspt": [...]}}}
    portal: str = ""                         # mc serv's address when its page answers on this Mac, else ""
    portal_address: str = PORTAL_DEFAULT     # the address that is asked (setting mcserve_url)

    def row(self, name):
        return next((r for r in self.rows if r.name == name), None)


def pick(snap, wanted=None):
    """The world the pages are about: the one chosen, else the first one running, else the first."""
    chosen = snap.row(wanted) if wanted else None
    if chosen:
        return chosen
    return next((r for r in snap.rows if r.state in ("running", "starting")), snap.rows[0] if snap.rows else None)


# ---------- small formatters ----------
def fmt_age(seconds):
    if seconds is None:
        return "never"
    s = int(seconds)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def fmt_clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


def fmt_rate(kbs):
    return f"{kbs:.0f} KB/s" if kbs < 1000 else f"{kbs / 1024:.1f} MB/s"


def hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts))


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------- status ----------
def lagging(r):
    return r.state == "running" and r.tps is not None and r.tps < LAG_TPS


def row_level(r):
    if r.state == "crashed":
        return "bad"
    if lagging(r):
        return "warn"
    if r.state == "starting" or r.busy or r.countdown:
        return "busy"
    return "good" if r.state == "running" else "off"


def state_word(r):
    if r.countdown:
        left = f" in {fmt_clock(r.countdown_left)}" if r.countdown_left is not None else ""
        return ("Restarting" if r.countdown == "restart" else "Stopping") + left
    if r.busy:
        return r.busy[:1].upper() + r.busy[1:]
    if lagging(r):
        return "Lagging"
    return {"running": "Online", "starting": "Starting", "stopped": "Stopped", "crashed": "Crashed"}.get(r.state, r.state.capitalize())


def attention(snap):
    """[(level, sentence)] for everything that needs a look, worst first."""
    out = []
    for r in snap.rows:
        if r.state == "crashed":
            out.append(("bad", f"{r.name} crashed"))
        elif lagging(r):
            out.append(("warn", f"{r.name} is lagging ({r.tps:.1f} TPS)"))
    n = snap.net
    if snap.wanted_vpn and n.get("vpn_on"):
        if n.get("docker") is False:
            out.append(("warn", "Docker is not running"))
        elif n.get("tunnel") == "down":
            out.append(("warn", "Internet play is down"))
    if snap.agent == "down":
        out.append(("warn", "Background agent is not running"))
    return sorted(out, key=lambda item: -RANK[item[0]])


def vpn_up(snap):
    """The Docker VPN (internet play) is running, or is still being asked about: a reason for the icon to be there."""
    return snap.net.get("tunnel") in ("ok", "connecting", "checking")


def level(snap, pending=None):
    """The colour of the dot on the menu bar icon: the worst thing going on."""
    vpn_level = {"ok": "good", "connecting": "busy"}.get(snap.net.get("tunnel"), "off")
    levels = [row_level(r) for r in snap.rows] + [lv for lv, _ in attention(snap)] + [vpn_level]
    if any(p.phase == "working" for p in (pending or {}).values()):
        levels.append("busy")                                # something was just asked for
    return max(levels, key=RANK.get, default="off")


def summary(snap):
    rows = snap.rows
    if not rows:
        return "No servers yet"
    internet = {"ok": "internet ready", "connecting": "internet connecting"}.get(snap.net.get("tunnel"), "")
    on = [r for r in rows if r.state == "running"]
    starting = [r for r in rows if r.state == "starting"]
    if on:
        text = f"{on[0].name} online" if len(on) == 1 else f"{len(on)} of {len(rows)} servers online"
    elif starting:
        text = f"{starting[0].name} is starting" if len(starting) == 1 else f"{len(starting)} servers starting"
    elif internet:
        text = "Servers stopped"
    else:
        return "Everything is stopped"
    players = sum(len(r.players) for r in on)
    return " | ".join([text, *([plural(players, "player")] if players else []), *([internet] if internet else [])])


def headline(snap):
    """(text, level) for the top of the popover: the worst problem if there is one, else the summary."""
    att = attention(snap)
    return (att[0][1], att[0][0]) if att else (summary(snap), level(snap))


def bar_title(snap, show=True):
    """The number next to the icon: everyone online, or nothing."""
    n = sum(len(r.players) for r in snap.rows if r.state == "running")
    return str(n) if show and n else ""


def tooltip(snap):
    return f"Minecraft Local: {headline(snap)[0]}"


def best_address(r):
    """(label, text) of the address to hand out first: Wi-Fi (or the local name), then the internet one, then this Mac."""
    for wanted in (("Wi-Fi", "Local name"), ("Internet",), ("This Mac",)):
        for label, text in r.addresses:
            if label in wanted:
                return label, text
    return "", ""


def address_of(r, label):
    return next((text for lab, text in r.addresses if lab == label), None)


# ---------- what was asked for, until the answer shows ----------
WORKING = {"start": "Starting...", "stop": "Stopping...", "restart": "Restarting...", "backup": "Backing up...",
           "cancel": "Cancelling...", "invite": "Copying..."}
DONE = {"start": "Started", "stop": "Stopped", "restart": "Restarted", "backup": "Backup made", "cancel": "Cancelled",
        "invite": "Invite copied. Paste it to your friends."}
FAILED = {"start": "Couldn't start", "stop": "Couldn't stop", "restart": "Couldn't restart", "backup": "Couldn't back up",
          "cancel": "Couldn't cancel", "set": "Couldn't save", "invite": "Couldn't copy the invite"}
TICK_SECONDS = 6           # how long the tick stays; a failure stays until it is clicked away or something else is asked
START_GRACE = 10           # a world still stopped this long after its start returned did not stay up
MOTION = ("start", "stop", "restart", "cancel")


@dataclass(frozen=True)
class Pending:
    """One button press and how it is going. `token` tells a late answer from the press that replaced it."""
    world: str
    action: str
    token: int = 0
    phase: str = "working"       # working | done | failed
    message: str = ""
    since: float = 0.0           # when the phase began (monotonic)
    returned: bool = False       # the call came back; a start then waits for the world to be seen online


def finish(p, message, failed, how, now):
    """The Pending after its call returned, or None when there is nothing left to say."""
    if failed:
        return replace(p, phase="failed", message=f"{FAILED.get(p.action, 'It did not work')}: {message}", since=now)
    if p.action == "set":                                    # a switch already shows its new value: only a restart is news
        return replace(p, phase="done", message=message, since=now) if "Restart" in message else None
    if how == "warn" and message:                            # a countdown started: say what the service said
        return replace(p, phase="done", message=message, since=now)
    if p.action in ("start", "restart"):
        return replace(p, returned=True, since=now)
    return replace(p, phase="done", message=DONE.get(p.action, message), since=now)


def settle(p, r, now):
    """Look at the world again: the Pending as it is now, or None when it has had its say."""
    if p is None or r is None:
        return None
    if p.phase == "working":
        if not p.returned:
            return p
        if r.state == "running":
            return replace(p, phase="done", message=DONE[p.action], since=now, returned=False)
        if r.state == "crashed" or (r.state == "stopped" and now - p.since > START_GRACE):
            return replace(p, phase="failed", since=now, returned=False,
                           message=f"{FAILED[p.action]}: it stopped again. Open Dashboard to see why.")
        return p
    if p.phase == "done":
        return p if now - p.since < TICK_SECONDS else None
    if p.action in ("start", "restart") and r.state == "running":
        return None                                          # it came up after all
    return p


def word_of(r, p=None):
    """The world's state in words, counting what was just asked for."""
    if p is not None and p.phase == "working" and p.action in WORKING:
        return WORKING[p.action]
    word = state_word(r)
    return word + "..." if word in ("Starting", "Stopping", "Restarting") else word


def level_of(r, p=None):
    return "busy" if p is not None and p.phase == "working" else row_level(r)


def in_motion(snap, pending=None):
    """Something is starting or stopping: the only time the open popover looks every second."""
    if any(p.phase == "working" and p.action in MOTION for p in (pending or {}).values()):
        return True
    return any(r.state == "starting" or r.countdown or (r.busy or "").split(" ")[0] in ("starting", "stopping", "restarting")
               for r in snap.rows)


MESSAGE_CHARS, MESSAGE_LINES = 44, 4


def message_lines(text):
    return textwrap.wrap(text, MESSAGE_CHARS)[:MESSAGE_LINES] or [""]


# ---------- blocks ----------
@dataclass(frozen=True)
class Button:
    label: str
    symbol: str
    action: str
    arg: str = ""
    enabled: bool = True
    primary: bool = False
    tip: str = ""


@dataclass(frozen=True)
class Block:
    kind: str            # one of HEIGHT's keys
    label: str = ""
    value: str = ""
    level: str = ""      # "" | good | busy | warn | bad | off: the dot (kv, event) or the bar colour ("" = the XP green)
    frac: float = 0.0
    copy: str = ""       # clicking a kv row copies this
    tag: str = ""        # a player's "OP", the setting a toggle switches, a chart's caption, the chosen world
    buttons: tuple = ()  # a button row's buttons, a stepper's minus and plus, a tab strip's tabs, a world's button
    values: tuple = ()   # a chart's numbers (hero, spark)
    action: str = ""     # what clicking the row does ("" on a toggle = switch one of the menu bar's own settings)
    arg: str = ""
    tip: str = ""


CAT_CHANCE = 0.35        # of the popover openings that have an empty page to put one on


def cat_block(luck, where):
    """[] or one cat for an empty page. `luck` is a number in [0, 1) rolled once per opening of the popover (None = no cats),
    so the same cat stays while the popover is open and it never flickers between refreshes."""
    if luck is None or luck >= CAT_CHANCE:
        return []
    return [Block("cat", cat.pick(where, luck / CAT_CHANCE))]       # the cats of that place (a sleeping one for a stopped server ...)


def idle_place(r):
    """Which cats suit a server that is not running: a crashed one is sad, a starting one excited, a stopped one sleepy."""
    return r.state if r.state in ("crashed", "starting") else "stopped"


def kv(label, value, lv="", copy="", action="", arg="", tip=""):
    return Block("kv", label, value, lv, copy=copy, action=action, arg=arg, tip=tip)


def bar(label, frac, text, lv=""):
    return Block("bar", label, text, lv, frac=max(0.0, min(1.0, frac)))


def section(title):
    return Block("section", title)


def note(title, text=""):
    return Block("note", title, text)


def hint(text):
    return Block("hint", text)


def message_block(p):
    """[] or the line that says how the last button went: a tick, or why it failed. Clicking it puts it away."""
    if p is None or p.phase == "working" or not p.message:
        return []
    return [Block("message", p.message, level="good" if p.phase == "done" else "bad", action="dismiss", arg=p.world,
                  tip="Click to hide this")]


TIPS = {"start": "Start this world", "stop": "Stop this world", "restart": "Stop this world and start it again",
        "backup": "Save a backup of this world now", "cancel": "Stop the countdown", "invite": "Copy an invite to send to friends"}


def act(label, symbol, action, arg, enabled=True, primary=False):
    return Button(label, symbol, action, arg, enabled, primary, TIPS.get(action, ""))


def actions(r, p=None, portal=""):
    """The buttons for a world: only what can be done to it now. What was just asked for shows as such at once; a world mc serv
    runs is stopped there; all are dimmed while another operation holds it; only Cancel while a countdown runs."""
    if p is not None and p.phase == "working":
        waiting = Button(WORKING.get(p.action, "Working..."), "hourglass", p.action, r.name, enabled=False, tip="Working on it")
        if p.action == "start" and r.state == "starting":
            return (waiting, act("Stop", "stop.fill", "stop", r.name))
        return (waiting,)
    if r.mcserve:
        return (Button("Stop in mc serv", "arrow.up.forward.square", "portal", portal, enabled=bool(portal),
                       tip="mc serv runs this world. Stop it there." if portal else
                       "mc serv runs this world, but its page is not answering"),)
    if r.countdown:
        return (act("Cancel " + r.countdown, "xmark.circle", "cancel", r.name),)
    free = not r.busy
    stop = act("Stop", "stop.fill", "stop", r.name, enabled=free)
    if r.state == "starting":
        return (stop,)
    if r.state == "running":
        return (stop, act("Restart", "arrow.clockwise", "restart", r.name, enabled=free),
                act("Back up", "externaldrive", "backup", r.name, enabled=free))
    return (act("Start", "play.fill", "start", r.name, enabled=free, primary=True),
            act("Back up", "externaldrive", "backup", r.name, enabled=free))


def warning(r, action):
    """None, or what to ask before stopping/restarting a server with people on it: (title, text, warn button, now button)."""
    if action not in ("stop", "restart") or r is None or r.state != "running" or not r.players:
        return None
    verb = "Restart" if action == "restart" else "Stop"
    return (f"{plural(len(r.players), 'player')} online on {r.name}",
            f"{verb} now, or tell them in the game and {verb.lower()} in one minute?",
            f"Warn Players, {verb} in 1 Minute", f"{verb} Now")


def spark(label, values, text, lv=""):
    return Block("spark", label, text, lv, values=tuple(values))


def hero(r, snap, p=None):
    """The card at the top of the Overview: the state in big letters, what the server is, and the last hour as a small chart."""
    up = f"up {fmt_uptime(r.uptime_s)}" if r.state == "running" and r.uptime_s is not None else ""
    sub_line = " | ".join(x for x in (r.label, up) if x)
    players = snap.history.get("servers", {}).get(r.name, {}).get("players", []) if r.state == "running" else []
    return Block("hero", word_of(r, p), sub_line, level_of(r, p), tag="players, last hour", values=tuple(players))


HERO_DOT = 18                             # the state word starts this far right of the text edge (after the coloured dot)
HERO_CHART_X, HERO_CHART_GAP, HERO_CHART_MIN = 196, 12, 60


def hero_chart(word_w):
    """Where the hero card's chart goes, (x, width, gap between bars), given the state word's width; None when there is no room.
    The chart starts after the word, never under it: "Restarting in 0:40" is wider than the left half of the card."""
    word_end = PAD + HERO_DOT + word_w
    x = max(HERO_CHART_X, math.ceil(word_end) + HERO_CHART_GAP)
    w = PAGE_W - PAD - x
    if w < HERO_CHART_MIN:
        return None
    return x, w, (1.5 if w >= 110 else 1.0)  # a narrower chart keeps all its bars, with thinner gaps


def other_trouble(snap, current):
    """(level, sentence, action, arg) for the worst thing the page about `current` does not show itself, or None."""
    out = []
    for r in snap.rows:
        if r.name != current and r.state == "crashed":
            out.append(("bad", f"{r.name} crashed", "world", r.name))
        elif r.name != current and lagging(r):
            out.append(("warn", f"{r.name} is lagging", "world", r.name))
    for lv, text in attention(snap):
        if text in ("Docker is not running", "Internet play is down"):
            out.append((lv, text, "more", "internet"))
        elif text.startswith("Background"):
            out.append((lv, text, "more", "activity"))
    return sorted(out, key=lambda item: -RANK[item[0]])[0] if out else None


def no_worlds(luck=None):
    return [note("No worlds yet", "Make one with: mc create <name>"), *cat_block(luck, "free")]


def overview(snap, r, luck=None, p=None):
    if r is None:
        return no_worlds(luck)
    out = []
    trouble = other_trouble(snap, r.name)
    if trouble:
        lv, text, action, arg = trouble
        out.append(Block("banner", text, level=lv, action=action, arg=arg, tip="Show it"))
    out.append(hero(r, snap, p))
    if r.mcserve:
        out.append(kv("Run by", "mc serv"))
    if r.state == "running":
        out.append(kv("Players", f"{len(r.players)} of {r.max_players}" if r.max_players else str(len(r.players)),
                      action="page", arg="players", tip="Show who is on"))
    else:
        out.append(kv("Last backup", fmt_age(r.last_backup) if r.last_backup is not None else "none yet"))
    _, text = best_address(r)
    if text:
        out.append(kv("Address", text, copy=text))
    if r.state == "running" and r.ram_gb is not None and r.ram_max_gb:
        out.append(bar("Memory", r.ram_gb / r.ram_max_gb, f"{r.ram_gb:.1f} of {r.ram_max_gb} GB"))
    if r.mcserve and not snap.portal:
        out.append(hint(f"mc serv is not answering at {snap.portal_address.split('//')[-1]}. Its address is under More, Menu bar."))
    out += message_block(p)
    out.append(Block("buttons", buttons=actions(r, p, snap.portal)))
    return out


PLAYERS_SHOWN = 8


def players_page(snap, r, luck=None, p=None, start=0):
    if r is None:
        return no_worlds(luck)
    names = sorted(r.players, key=str.lower) if r.state == "running" else []
    if r.state != "running":
        out = [note(f"{r.name} is {word_of(r, p).lower().rstrip('.')}", "Players show up here while it is online"),
               *cat_block(luck, idle_place(r))]
    elif not names:
        out = [note("No one online", "Copy the invite and send it to friends"), *cat_block(luck, "quiet")]
    else:
        start = start if 0 <= start < len(names) else 0
        per = PLAYERS_SHOWN - 2 if message_block(p) else PLAYERS_SHOWN        # a message takes the room of two names
        shown = names[start:start + per]
        out = [section(f"Online ({len(names)}{f' of {r.max_players}' if r.max_players else ''})")]
        out += [Block("player", name, tag="OP" if name in r.ops else "") for name in shown]
        if len(names) > per:
            rest = len(names) - start - len(shown)
            out.append(Block("more", f"+{rest} more" if rest else "Back to the first", action="players",
                             arg=str(start + per if rest else 0), tip="Show the others"))
    out += message_block(p)
    out.append(Block("buttons", buttons=(act("Copy invite for friends", "square.and.arrow.up", "invite", r.name),)))
    return out


# ---------- the list of worlds ----------
WORLDS_SHOWN = 7
WORLD_BTN_W = 100


def world_top(count, top):
    """The first world shown, kept inside the list."""
    return max(0, min(top, count - WORLDS_SHOWN))


def world_line(r, p=None):
    """The second line of a world's row."""
    if p is not None and p.phase == "failed":
        return p.message
    parts = [word_of(r, p)]
    if r.state == "running" and r.players and not parts[0].endswith("..."):
        parts.append(plural(len(r.players), "player"))
    if r.mcserve:
        parts.append("run by mc serv")
    return ", ".join(parts)


def world_button(r, p=None, portal=""):
    """The one button of a world's row: Start, or Stop (or what is under way)."""
    first = actions(r, p, portal)
    if len(first) == 2 and not first[0].enabled and first[0].symbol == "hourglass":
        return first[1]                                                       # loading: it can still be stopped
    button = first[0]
    if r.mcserve and button.action == "portal":
        return replace(button, label="Stop")
    if button.action == "cancel":
        return replace(button, label="Cancel")
    return button


def worlds_page(snap, current, pending=None, top=0, luck=None):
    if not snap.rows:
        return no_worlds(luck)
    top, pending = world_top(len(snap.rows), top), pending or {}
    out = [section("Your worlds")]
    if top:
        out.append(Block("more", f"{top} more above", action="scroll", arg="-1", tip="Show the worlds above"))
    for r in snap.rows[top:top + WORLDS_SHOWN]:
        p = pending.get(r.name)
        out.append(Block("world", r.name, world_line(r, p), level_of(r, p), tag="current" if r.name == current else "",
                         buttons=(world_button(r, p, snap.portal),), action="world", arg=r.name,
                         tip=p.message if p is not None and p.phase == "failed" else f"Show {r.name}"))
    below = len(snap.rows) - top - WORLDS_SHOWN
    if below > 0:
        out.append(Block("more", f"{below} more below", action="scroll", arg="1", tip="Show the worlds below"))
    return out


TUNNEL_WORDS = {"ok": ("healthy", "good"), "connecting": ("connecting...", "busy"), "down": ("stopped", "bad"),
                "checking": ("checking...", "")}


def network_page(snap, r):
    n = snap.net
    mode = n.get("share_mode")
    out = [section("Join"), kv("Sharing", {"hidden": "Hidden", "local": "Local name"}.get(mode, "Default (Wi-Fi address)"))]
    wifi = next(((lab, text) for lab, text in (r.addresses if r else []) if lab in ("Wi-Fi", "Local name")), None)
    if wifi:
        out.append(kv(wifi[0], wifi[1], copy=wifi[1]))
    elif mode == "hidden":
        out.append(kv("Wi-Fi", "hidden", "off"))
    else:
        out.append(kv("Local name", "not published yet", "warn"))
    out.append(section("Internet play"))
    if not n.get("vpn_on"):
        out.append(kv("Docker VPN", "not set up", "off"))
    else:
        docker = n.get("docker")
        out.append(kv("Docker", "checking..." if docker is None else "running" if docker else "not running",
                      "" if docker is None else "good" if docker else "bad"))
        word, lv = TUNNEL_WORDS.get(n.get("tunnel"), ("unknown", ""))
        out.append(kv("VPN tunnel", word, lv))
        fwd = n.get("forward_state")
        out.append(kv("Forwarder", fwd or "-", "good" if fwd == "running" else "bad" if fwd else ""))
        port = n.get("port")
        out.append(kv("Forwarded port", str(port) if port else "waiting for Proton", "good" if port else "busy"))
        target = snap.row(n.get("forward_server")) if n.get("forward_server") else None
        public = address_of(target, "Internet") if target and n.get("tunnel") == "ok" else None    # never a stale address after a drop
        out.append(kv("Address", public or "not ready", "good" if public else "busy", copy=public or ""))
        where = n.get("exit")
        if where:
            lag = n.get("latency")
            out.append(kv("Exit", where + (f" | {lag:.0f} ms" if lag else "")))
        proxy = n.get("proxy_up")
        if proxy is not None:
            out.append(kv("Sign-in proxy", "up" if proxy else "down", "good" if proxy else "warn"))
    if n.get("mac_vpn"):
        out.append(kv("This Mac's VPN", "on" + (" | blocks the Wi-Fi" if n.get("proton_lan") is False else ""),
                      "warn" if n.get("proton_lan") is False else ""))
    else:
        out.append(kv("This Mac's VPN", "off"))
    return out


def system_page(snap):
    s = snap.system
    if s is None:
        return [note("Reading the Mac...")]
    disk_used = 1 - s.disk_free_gb / s.disk_total_gb if s.disk_total_gb else 0
    out = [bar("CPU", s.cpu_percent / 100, f"{s.cpu_percent:.0f}%", "warn" if s.cpu_percent >= BUSY_CPU else ""),
           bar("Memory", s.ram_percent / 100, f"{s.ram_used_gb:.1f} of {s.ram_total_gb:.0f} GB", "warn" if s.ram_percent >= 90 else ""),
           bar("Disk", disk_used, f"{s.disk_free_gb:.0f} GB free", "warn" if s.disk_free_gb < 10 else ""),
           kv("Network", f"up {fmt_rate(s.net_up_kbs)} | down {fmt_rate(s.net_down_kbs)}"),
           kv("Load", " ".join(f"{x:.1f}" for x in s.load))]
    if s.battery is not None:
        out.append(kv("Battery", f"{s.battery}%" + (" | on battery" if s.on_battery else " | plugged in"),
                      "warn" if s.on_battery and s.battery < 20 else ""))
    live = [r for r in snap.rows if r.state in ("running", "starting") and r.ram_gb is not None][:3]
    if live:
        out.append(section("Worlds"))
        for r in live:
            out.append(kv(r.name, f"{r.ram_gb:.1f} GB" + (f" | {r.cpu:.0f}% CPU" if r.cpu is not None else ""), row_level(r)))
    return out


def numbers_page(snap, r, luck=None):
    """The technical numbers of one world."""
    if r is None:
        return no_worlds(luck)
    out = [kv("Version", r.label or "-"), kv("Port", str(r.port) if r.port else "-")]
    if r.state == "running":
        if r.uptime_s is not None:
            out.append(kv("Up for", fmt_uptime(r.uptime_s)))
        if r.mspt is not None and r.tps is not None:
            out.append(bar("Tick", r.mspt / TICK_BUDGET_MS, f"{r.mspt:.1f} ms | {r.tps:.1f} TPS", "warn" if lagging(r) else "good"))
        if r.cpu is not None:
            out.append(bar("CPU", r.cpu / 100, f"{r.cpu:.0f}%", "warn" if r.cpu >= BUSY_CPU else ""))
        if r.ram_gb is not None and r.ram_max_gb:
            out.append(bar("Memory", r.ram_gb / r.ram_max_gb, f"{r.ram_gb:.1f} of {r.ram_max_gb} GB"))
    out += [kv("Whitelist", r.whitelist or "off"),
            kv("Operators and bans", f"{r.ops_count} ops | {r.banned_count} banned"),
            kv("Last backup", f"{fmt_age(r.last_backup)} | {r.backups} kept" if r.last_backup is not None else "none yet")]
    return out


EVENT_LEVEL = {"start": "good", "join": "good", "stop": "off", "leave": "off", "kill": "bad", "crash": "bad", "alert": "warn",
               "backup": "busy", "vpn": "busy", "restart": "busy"}
EVENTS_SHOWN = 3


def activity_page(snap, r, luck=None):
    out = [section("Recent")]
    recent = events.recent(EVENTS_SHOWN)
    if not recent:
        out += [note("Nothing yet", "Starts, stops, backups and joins show up here"), *cat_block(luck, "log")]
    for e in reversed(recent):
        who = f"{e['server']}: " if e.get("server") else ""
        out.append(Block("event", hhmm(e["ts"]), " ".join((who + str(e.get("text", ""))).split()), EVENT_LEVEL.get(e.get("kind"), "")))
    if recent:
        out.append(section("Last hour"))
        mine = snap.history.get("servers", {}).get(r.name, {}) if r else {}
        if r:
            out.append(spark("Players", mine.get("players", []), str(len(r.players)) if r.state == "running" else "-", "good"))
            out.append(spark("Tick (ms)", mine.get("mspt", []), f"{r.mspt:.1f}" if r.mspt is not None else "-", "warn" if lagging(r) else "good"))
        out.append(spark("Mac CPU", snap.history.get("cpu", []), f"{snap.system.cpu_percent:.0f}%" if snap.system else "-"))
    agent = {"ok": ("running", "good"), "down": ("not running", "warn"), "missing": ("not installed", "off")}
    out.append(kv("Background helper", *agent.get(snap.agent, ("checking...", ""))))
    return out


PREF_LABELS = (("menubar_count", "Show player count"), ("menubar", "Show the icon when a world starts"),
               ("menubar_stay", "Keep the icon when nothing runs"), ("cats", "Cats on empty pages"))


def menubar_page(snap, r=None, luck=None):
    """The icon's own switches."""
    out = [section("Menu bar")]
    for key, label in PREF_LABELS:
        out.append(Block("toggle", label, "on" if snap.prefs.get(key, DEFAULT_PREFS[key]) else "off", tag=key))
    out.append(kv("mc serv address", snap.portal_address.split("//")[-1], action="address", tip="Change where Open mc serv goes"))
    out.append(hint("The icon stays even when nothing runs." if snap.prefs.get("menubar_stay", True) else
                    "The icon leaves about 20 seconds after the last world stops."))
    return out


# ---------- the Settings tab: one world's settings ----------
SERVER_SUBS = ("play", "world", "access", "auto")
SUB_TITLES = {"play": "Play", "world": "World", "access": "Access", "auto": "Auto"}
EDITABLE = {"play": ("difficulty", "gamemode", "pvp", "allow-flight", "hardcore"),
            "world": ("view-distance", "simulation-distance", "max-players", "spawn-protection", "player-idle-timeout"),
            "access": ("white-list", "online-mode", "motd"),
            "auto": ("autostart", "keep_alive", "autobackup", "backup_keep", "ram_gb", "gc")}
READ_ONLY = ("online-mode", "motd")           # shown, never edited from here: one tap on the first would lock out offline players
EDITABLE_KEYS = frozenset(k for keys in EDITABLE.values() for k in keys) - frozenset(READ_ONLY)
RESTART_KEYS = ("ram_gb", "gc")
STEP = {"max-players": 1, "player-idle-timeout": 5}
SHORT = {"gamemode": "Game mode", "allow-flight": "Allow flight", "view-distance": "View distance",
         "simulation-distance": "Simulation distance", "spawn-protection": "Spawn protection",
         "player-idle-timeout": "Kick if idle (minutes)", "white-list": "Whitelist", "online-mode": "Paid accounts only",
         "motd": "Server list message", "autostart": "Start at login", "keep_alive": "Restart after a crash",
         "autobackup": "Back up on stop", "backup_keep": "Backups to keep", "ram_gb": "Max memory (GB)",
         "gc": "Memory cleanup", "pvp": "Players can fight"}
YES_NO = {"true": "Yes", "false": "No"}


def set_arg(server, key, value):
    """What a click on a setting carries: the server, the setting and the new value (menubar.perform splits it again)."""
    return f"{server}\t{key}\t{value}"


def setting_block(r, key):
    """One row of the editor: a switch, a stepper or plain text, or None when this server's version has no such setting."""
    s, val = settings_schema.BY_KEY.get(key), r.settings.get(key)
    if s is None or val is None:
        return None
    up = r.state in ("running", "starting")
    locked = r.mcserve or key in READ_ONLY
    restart = up and not locked and (key in RESTART_KEYS or (s in settings_schema.PROPS and not s.live))
    label = SHORT.get(key, s.label.split(" (")[0]) + (" *" if restart else "")
    if locked:
        return kv(label, YES_NO.get(val, val) if s.kind == "bool" else val or "-")
    if s.kind == "bool":
        on = val == "true"
        return Block("toggle", label, "on" if on else "off", tag=set_arg(r.name, key, "false" if on else "true"), action="set",
                     tip=s.label)
    if s.kind == "int" and val.lstrip("-").isdigit():
        n, lo, hi = int(val), s.min, s.max
        step = STEP.get(key) or (1 if (hi - lo) <= 64 else 5)
        return Block("stepper", label, val, tip=s.label, buttons=(
            Button("-", "minus", "set", set_arg(r.name, key, max(lo, n - step)), enabled=n > lo, tip=f"Less: {s.label}"),
            Button("+", "plus", "set", set_arg(r.name, key, min(hi, n + step)), enabled=n < hi, tip=f"More: {s.label}")))
    if s.kind == "choice" and val in s.choices:
        i, k = s.choices.index(val), len(s.choices)
        return Block("stepper", label, val, tip=s.label, buttons=(
            Button("<", "chevron.left", "set", set_arg(r.name, key, s.choices[(i - 1) % k]), tip=f"Previous: {s.label}"),
            Button(">", "chevron.right", "set", set_arg(r.name, key, s.choices[(i + 1) % k]), tip=f"Next: {s.label}")))
    return kv(label, val or "-")


def tab_strip(subs, titles, chosen):
    return Block("tabs", buttons=tuple(Button(titles[k], "", "sub", k, primary=(k == chosen)) for k in subs))


def server_page(snap, r, sub=None, luck=None, p=None):
    if r is None:
        return no_worlds(luck)
    sub = sub if sub in SERVER_SUBS else "play"
    out = [tab_strip(SERVER_SUBS, SUB_TITLES, sub)]
    rows = [b for b in (setting_block(r, key) for key in EDITABLE[sub]) if b is not None]
    if not rows:
        return out + [note("Start the world once", "Its settings file is made the first time it starts")]
    out += rows
    starred = any(b.label.endswith(" *") for b in rows)
    if r.mcserve:
        out.append(hint("mc serv runs this world. Change its settings there."))
        out += message_block(p)
        out.append(Block("buttons", buttons=(Button("Open mc serv", "arrow.up.forward.square", "portal", snap.portal,
                                                    enabled=bool(snap.portal), tip="Open mc serv in the browser"),)))
    elif starred and r.state == "running":                     # the footnote becomes the button that does it (it asks first if people are on)
        out += message_block(p)
        button = act("Restart to apply * changes", "arrow.clockwise", "restart", r.name, enabled=not r.busy and not r.countdown)
        if p is not None and p.phase == "working":
            button = actions(r, p)[0]
        out.append(Block("buttons", buttons=(button,)))
    else:
        out.append(hint("Changes apply at once where the game allows it." if r.state == "running" else
                        "Saved now, used when the world starts."))
        out += message_block(p)
    return out


def build_page(page, snap, name=None, luck=None, sub=None, pending=None, start=0):
    """The blocks of one tab, for the world called `name` (or the default pick). `luck`: see cat_block. `sub`: which part of the
    Settings or More tab is open. `pending`: {world: Pending}. `start`: the first player shown."""
    r = pick(snap, name)
    p = pending.get(r.name) if pending and r else None
    if page == "players":
        return players_page(snap, r, luck, p, start)
    if page == "settings":
        return server_page(snap, r, sub, luck, p)
    if page == "more":
        sub = sub if sub in MORE_SUBS else "world"
        builders = {"world": lambda: numbers_page(snap, r, luck), "mac": lambda: system_page(snap),
                    "internet": lambda: network_page(snap, r), "activity": lambda: activity_page(snap, r, luck),
                    "menubar": lambda: menubar_page(snap, r, luck)}
        return [tab_strip(MORE_SUBS, MORE_TITLES, sub), *builders[sub]()]
    return overview(snap, r, luck, p)


# ---------- layout and clicks ----------
HEIGHT = {"section": 24, "banner": 32, "hero": 72, "kv": 28, "bar": 40, "spark": 40, "stepper": 32, "player": 28, "event": 28,
          "more": 28, "toggle": 32, "tabs": 36, "hint": 40, "note": 96, "cat": 78, "message": 32, "world": 44, "buttons": 44}
BUTTON_TOP, BUTTON_H, BUTTON_GAP = 6, 32, 8
CARD_PAD = 12
STEP_BTN, STEP_VALUE, STEP_GAP = 28, 76, 4      # a stepper is [ - ] value [ + ], flush with the card's right edge
TAB_GAP, TAB_H = 4, 28


@dataclass(frozen=True)
class Region:
    x: float
    y: float
    w: float
    h: float
    action: str          # "" = nothing happens (a disabled button)
    arg: str = ""
    tip: str = field(default="", compare=False)          # shown when the pointer rests on it
    spoken: str = field(default="", compare=False)       # what VoiceOver says
    role: str = field(default="button", compare=False)   # button | check | tab
    on: bool = field(default=False, compare=False)       # a ticked switch, the open tab


@dataclass(frozen=True)
class Placed:
    block: Block
    y: float
    h: float
    regions: tuple = ()


def block_height(b):
    if b.kind == "message":
        return max(HEIGHT["message"], 14 + 18 * len(message_lines(b.label)))
    return HEIGHT[b.kind]


def spoken(b):
    """What VoiceOver says for a block that can't be clicked."""
    if b.kind in ("kv", "bar", "spark", "stepper"):
        return f"{b.label}: {b.value}"
    if b.kind in ("hero", "note", "event"):
        return ". ".join(x for x in (b.label, b.value) if x)
    if b.kind == "player":
        return b.label + (", operator" if b.tag else "")
    if b.kind == "world":
        return f"{b.label}, {b.value}"
    if b.kind == "cat":
        return "A small cat"
    return b.label if b.kind in ("section", "hint", "banner", "message", "more") else ""


def _regions(b, y, h, width):
    if b.kind == "buttons":
        n = len(b.buttons)
        w = (width - BUTTON_GAP * (n - 1)) / n
        return tuple(Region(i * (w + BUTTON_GAP), y + BUTTON_TOP, w, BUTTON_H, bt.action if bt.enabled else "", bt.arg,
                            tip=bt.tip, spoken=bt.label if bt.enabled else f"{bt.label}, not available")
                     for i, bt in enumerate(b.buttons))
    if b.kind == "kv" and b.copy:
        return (Region(0, y, width, h, "copy", b.copy, tip="Click to copy", spoken=f"{b.label}: {b.value}. Copy"),)
    if b.kind in ("kv", "banner", "more", "message") and b.action:
        return (Region(0, y, width, h, b.action, b.arg, tip=b.tip, spoken=spoken(b)),)
    if b.kind == "toggle":
        on = b.value == "on"
        return (Region(0, y, width, h, b.action or "toggle", b.tag, tip=f"Turn {'off' if on else 'on'}: {b.tip or b.label}",
                       spoken=b.label, role="check", on=on),)
    if b.kind == "stepper":
        minus, plus = b.buttons
        px = width - CARD_PAD - STEP_BTN
        mx = px - STEP_GAP - STEP_VALUE - STEP_GAP - STEP_BTN
        return tuple(Region(x, y + (h - STEP_BTN) / 2, STEP_BTN, STEP_BTN, bt.action if bt.enabled else "", bt.arg, tip=bt.tip,
                            spoken=f"{bt.tip}, now {b.value}") for x, bt in ((mx, minus), (px, plus)))
    if b.kind == "tabs":
        n = len(b.buttons)
        w = (width - TAB_GAP * (n - 1)) / n
        return tuple(Region(i * (w + TAB_GAP), y + 4, w, TAB_H, bt.action, bt.arg, spoken=bt.label, role="tab", on=bt.primary)
                     for i, bt in enumerate(b.buttons))
    if b.kind == "world":
        button, = b.buttons
        bx = width - CARD_PAD / 2 - WORLD_BTN_W
        return (Region(bx, y + (h - MIN_HIT) / 2, WORLD_BTN_W, MIN_HIT, button.action if button.enabled else "", button.arg,
                       tip=button.tip, spoken=f"{button.label} {b.label}"),
                Region(0, y, bx - CARD_PAD / 2, h, b.action, b.arg, tip=b.tip, spoken=spoken(b), on=b.tag == "current"))
    return ()


def layout(blocks, width=PAGE_W, height=PAGE_H):
    """([Placed], total height). A button row (and the message above it) sits at the bottom of the page."""
    tail, first_tail = 0, len(blocks)
    while first_tail and blocks[first_tail - 1].kind in ("message", "buttons"):
        first_tail -= 1
        tail += block_height(blocks[first_tail])
    placed, y = [], 0
    for i, b in enumerate(blocks):
        if i == first_tail and blocks[-1].kind == "buttons":
            y = max(y, height - tail)
        h = block_height(b)
        placed.append(Placed(b, y, h, _regions(b, y, h, width)))
        y += h
    return placed, y


def hit(placed, x, y):
    """The clickable region under (x, y), or None. A disabled button has a region with no action, so a click on it is swallowed."""
    for p in placed:
        found = hit_regions(p.regions, x, y)
        if found:
            return found
    return None


def hit_regions(regions, x, y):
    for region in regions:
        if region.x <= x < region.x + region.w and region.y <= y < region.y + region.h:
            return region
    return None


def move_focus(regions, current, key):
    """Where the keyboard goes: `key` is "up", "down", "left", "right", "next" or "prev"; `current` a region (or None). Left and
    right stay in the row; up and down go to the nearest row, to what is closest sideways. Disabled regions are stepped over."""
    live = sorted((r for r in regions if r.action), key=lambda r: (r.y + r.h / 2, r.x))
    if not live:
        return None
    if current not in live:
        return live[-1] if key in ("up", "left", "prev") else live[0]
    i = live.index(current)
    if key in ("next", "prev"):
        return live[(i + (1 if key == "next" else -1)) % len(live)]
    current = live[i]
    middle, centre = current.y + current.h / 2, current.x + current.w / 2

    def same_row(r):
        return abs(r.y + r.h / 2 - middle) < min(r.h, current.h) / 2
    if key in ("left", "right"):
        row = sorted((r for r in live if same_row(r)), key=lambda r: r.x)
        return row[max(0, min(len(row) - 1, row.index(current) + (1 if key == "right" else -1)))]
    beyond = [r for r in live if not same_row(r) and (r.y + r.h / 2 > middle) == (key == "down")]
    if not beyond:
        return current
    nearest = beyond[0] if key == "down" else beyond[-1]
    line = nearest.y + nearest.h / 2
    return min((r for r in beyond if abs(r.y + r.h / 2 - line) < nearest.h / 2), key=lambda r: abs(r.x + r.w / 2 - centre))


CARD_KINDS = ("kv", "bar", "spark", "stepper", "player", "event", "more", "toggle", "world")


def cards(placed):
    """[(y, height, [y of each hairline])] for the rounded panels behind each run of rows; sections, notes, cats and buttons
    sit between them."""
    out, run = [], []
    for p in [*placed, None]:
        if p is not None and p.block.kind in CARD_KINDS:
            run.append(p)
        elif run:
            out.append((run[0].y, run[-1].y + run[-1].h - run[0].y, [r.y for r in run[1:]]))
            run = []
    return out


# ---------- the picker, the tabs and the footer ----------
def picker(snap, name=None, pending=None):
    """(name, state word, level) for the top row."""
    r = pick(snap, name)
    if r is None:
        return "No worlds yet", "", "off"
    p = (pending or {}).get(r.name)
    return r.name, word_of(r, p), level_of(r, p)


def header_regions(snap, page, name=None, pending=None, list_open=False):
    """The world picker and, unless the list of worlds is open, the tabs. In the popover's own coordinates."""
    world, word, _ = picker(snap, name, pending)
    top = Region(PAGE_X, PICKER_Y, PAGE_W, PICKER_H, "worlds", tip="Close the list" if list_open else "Show all worlds",
                 spoken=f"World: {world}{', ' + word if word else ''}. {'Close the list' if list_open else 'Show all worlds'}")
    if list_open:
        return (top,)
    w = (PAGE_W - TAB_GAP * (len(TABS) - 1)) / len(TABS)
    return (top, *(Region(PAGE_X + i * (w + TAB_GAP), TABS_Y, w, TABS_H, "page", key, spoken=TAB_TITLES[key], role="tab",
                          on=key == page) for i, key in enumerate(TABS)))


FOOTER_LABELS = {"dashboard": "Open Dashboard", "portal": "Open mc serv", "quit": "Quit"}
FOOTER_WIDTHS = {"dashboard": 134, "portal": 120, "quit": 56}


def footer(server="", portal=""):
    """The text actions at the bottom, relative to the footer's own top left corner: the dashboard, mc serv when its page answers,
    and Quit on the right."""
    wide = FOOTER_WIDTHS
    out = [Region(PAGE_X, 0, wide["dashboard"], FOOT_H, "dashboard", server, tip="Open the text dashboard in Terminal",
                  spoken="Open Dashboard")]
    if portal:
        out.append(Region(PAGE_X + wide["dashboard"] + 8, 0, wide["portal"], FOOT_H, "portal", portal,
                          tip="Open mc serv in the browser", spoken="Open mc serv"))
    out.append(Region(PAGE_X + PAGE_W - wide["quit"], 0, wide["quit"], FOOT_H, "quit", tip="Take the icon away. Worlds keep running.",
                      spoken="Quit the menu bar icon"))
    return tuple(out)
