"""What the menu bar popover says: status words, the five pages, and where everything sits. Pure (no AppKit, no calls into a
server; only the event log is read for the Activity page), so every sentence and every click target is tested here and
`menubar_mac.py` only paints what it is given.

A page is a list of Blocks. `layout()` turns them into rows with a y position and the clickable regions, `hit()` finds the region
under a point. Addresses shown anywhere come from `Row.addresses`, which `menubar.Collector` fills from `network.display_address`.
"""
import math
import time
from dataclasses import dataclass, field

from . import cat, events, settings_schema
from .resources import fmt_uptime

PAGES = ("overview", "players", "network", "system", "activity", "server", "settings")
PAGE_TITLES = {"overview": "Overview", "players": "Players", "network": "Network", "system": "System", "activity": "Activity",
               "server": "Server settings", "settings": "Menu bar"}
PAGE_SYMBOLS = {"overview": "square.grid.2x2", "players": "person.2", "network": "network", "system": "cpu", "activity": "clock",
                "server": "gearshape", "settings": "slider.horizontal.3"}

# The popover, top to bottom (points; y grows downwards): the grass block with a one-line headline, the server chips (only with two
# or more servers: one chip would only repeat the headline), the hotbar of page slots, the page's title row, the page itself, and
# a quiet footer. One side margin (PAGE_X) and one text edge (PAGE_X + PAD, where card text, titles and section labels all start).
POP_W = 340
PAGE_X = 16
PAGE_W = POP_W - 2 * PAGE_X
PAD = 12                                  # inside a card: the left and right edge of the text
LOGO = 22                                 # the grass block beside the headline
HEAD_Y, HEAD_H = 16, 24
CHIP_H, CHIP_GAP = 24, 6
SLOT_H, SLOT_GAP = 30, 6
LABEL_H = 18                              # the page's title row (a heading: sentence case, a little heavier than the section captions)
PAGE_H = 300
FOOT_H = 28
BAND_GAP = 12                             # between the header, the chips, the hotbar and (after the page) the footer


@dataclass(frozen=True)
class Frame:
    """Where the bands of the popover sit. Chosen when the popover opens: with one server there is no chip row, so it is shorter."""
    multi: bool
    head_y: int
    chips_y: int
    hotbar_y: int
    label_y: int
    page_y: int
    foot_y: int
    height: int


def frame(multi=False):
    y = HEAD_Y + HEAD_H + BAND_GAP
    chips_y = y
    if multi:
        y += CHIP_H + BAND_GAP
    label_y = y + SLOT_H + 8
    page_y = label_y + LABEL_H + 4
    foot_y = page_y + PAGE_H + BAND_GAP
    return Frame(multi, HEAD_Y, chips_y, y, label_y, page_y, foot_y, foot_y + FOOT_H + 14)


FRAME, FRAME_MULTI = frame(False), frame(True)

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
    settings: dict = field(default_factory=dict)    # {key: value} of the settings the Server settings page edits (strings, as settings_schema reads them)
    addresses: list = field(default_factory=list)   # [(label, text)] straight from network.display_address, nothing else


DEFAULT_PREFS = {"menubar_count": True, "menubar": True, "cats": True}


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

    def row(self, name):
        return next((r for r in self.rows if r.name == name), None)


def pick(snap, wanted=None):
    """The server the pages are about: the one chosen, else the first one running, else the first."""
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


def level(snap):
    """The colour of the dot on the menu bar icon: the worst thing going on."""
    vpn_level = {"ok": "good", "connecting": "busy"}.get(snap.net.get("tunnel"), "off")
    levels = [row_level(r) for r in snap.rows] + [lv for lv, _ in attention(snap)] + [vpn_level]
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


# ---------- blocks ----------
@dataclass(frozen=True)
class Button:
    label: str
    symbol: str
    action: str
    arg: str = ""
    enabled: bool = True
    primary: bool = False


@dataclass(frozen=True)
class Block:
    kind: str            # section | hero | kv | bar | spark | stepper | player | event | more | toggle | tabs | hint | note | cat | buttons
    label: str = ""
    value: str = ""
    level: str = ""      # "" | good | busy | warn | bad | off: the dot (kv, event) or the bar colour ("" = the accent colour)
    frac: float = 0.0
    copy: str = ""       # clicking a kv row copies this
    tag: str = ""        # a player's "OP", the setting a toggle switches, or a chart's caption
    buttons: tuple = ()  # a button row's buttons, a stepper's minus and plus, a tab strip's tabs
    values: tuple = ()   # a chart's numbers (hero, spark)
    action: str = ""     # what clicking a toggle does ("" = switch one of the menu bar's own settings)


CAT_CHANCE = 0.35        # of the popover openings that have an empty corner to put one in


def cat_block(luck, where):
    """[] or one cat for an empty space. `luck` is a number in [0, 1) rolled once per opening of the popover (None = no cats),
    so the same cat stays while the popover is open and it never flickers between refreshes."""
    if luck is None or luck >= CAT_CHANCE:
        return []
    return [Block("cat", cat.pick(where, luck / CAT_CHANCE))]       # the cats of that place (a sleeping one for a stopped server ...)


def idle_place(r):
    """Which cats suit a server that is not running: a crashed one is sad, a starting one excited, a stopped one sleepy."""
    return r.state if r.state in ("crashed", "starting") else "stopped"


def kv(label, value, lv="", copy=""):
    return Block("kv", label, value, lv, copy=copy)


def bar(label, frac, text, lv=""):
    return Block("bar", label, text, lv, frac=max(0.0, min(1.0, frac)))


def section(title):
    return Block("section", title)


def note(title, text=""):
    return Block("note", title, text)


def actions(r):
    """The buttons of the Overview page: only what can be done to this server now (a stopped one offers Start, a running one Stop),
    all dimmed while another operation holds it; just Cancel while a countdown is running."""
    if r.countdown:
        return (Button("Cancel " + r.countdown, "xmark.circle", "cancel", r.name),)
    free = not r.busy
    stop = Button("Stop", "stop.fill", "stop", r.name, enabled=free)
    if r.state == "starting":
        return (stop,)
    if r.state == "running":
        return (stop, Button("Restart", "arrow.clockwise", "restart", r.name, enabled=free),
                Button("Back up", "externaldrive", "backup", r.name, enabled=free))
    return (Button("Start", "play.fill", "start", r.name, enabled=free, primary=True),
            Button("Back up", "externaldrive", "backup", r.name, enabled=free))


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


def hero(r, snap):
    """The card at the top of the Overview: the state in big letters, what the server is, and the last hour as a small chart."""
    up = f"up {fmt_uptime(r.uptime_s)}" if r.state == "running" and r.uptime_s is not None else ""
    port = f"port {r.port}" if r.state != "running" else ""              # a running server's address (with the port) is the Join row below
    sub_line = " | ".join(x for x in (r.label, up, port) if x)
    players = snap.history.get("servers", {}).get(r.name, {}).get("players", [])
    return Block("hero", state_word(r), sub_line, row_level(r), tag="players, last hour", values=tuple(players))


HERO_DOT = 16                             # the state word starts this far right of the text edge (after the coloured dot)
HERO_CHART_X, HERO_CHART_GAP, HERO_CHART_MIN = 164, 12, 60


def hero_chart(word_w):
    """Where the hero card's chart goes, (x, width, gap between bars), given the state word's width; None when there is no room.
    The chart starts after the word, never under it: "Restarting in 0:40" is wider than the left half of the card."""
    word_end = PAD + HERO_DOT + word_w
    x = max(HERO_CHART_X, math.ceil(word_end) + HERO_CHART_GAP)
    w = PAGE_W - PAD - x
    if w < HERO_CHART_MIN:
        return None
    return x, w, (1.5 if w >= 110 else 1.0)  # a narrower chart keeps all its bars, with thinner gaps


def overview(snap, r, luck=None):
    if r is None:
        return [note("No servers yet", "Create one with: mc create <name>")]
    out = [hero(r, snap)]
    if r.state == "running":
        out.append(kv("Players", f"{len(r.players)} / {r.max_players}" if r.max_players else str(len(r.players))))
        _, text = best_address(r)
        if text:
            out.append(kv("Join", text, copy=text))
        if r.mspt is not None and r.tps is not None:
            out.append(bar("Tick", r.mspt / TICK_BUDGET_MS, f"{r.mspt:.1f} ms | {r.tps:.1f} TPS", "warn" if lagging(r) else "good"))
        if r.ram_gb is not None and r.ram_max_gb:
            out.append(bar("Memory", r.ram_gb / r.ram_max_gb, f"{r.ram_gb:.1f} / {r.ram_max_gb} GB"))
        if r.cpu is not None:
            out.append(bar("CPU", r.cpu / 100, f"{r.cpu:.0f}%", "warn" if r.cpu >= BUSY_CPU else ""))
    else:
        out.append(kv("Last backup", fmt_age(r.last_backup) if r.last_backup is not None else "none yet"))
        out += cat_block(luck, idle_place(r))
    out.append(Block("buttons", buttons=actions(r)))
    return out


MAX_PLAYERS_SHOWN = 3


def players_page(snap, r, luck=None):
    if r is None:
        return [note("No servers yet")]
    if r.state != "running":
        out = [note(f"{r.name} is {state_word(r).lower()}", "Players show up here while it is online"), *cat_block(luck, idle_place(r))]
    else:
        names = sorted(r.players, key=str.lower)
        if not names:
            out = [note("No one online", "Send them the invite below"), *cat_block(luck, "quiet")]
        else:
            out = [section(f"Online ({len(names)}{f' of {r.max_players}' if r.max_players else ''})")]
            for name in names[:MAX_PLAYERS_SHOWN]:
                out.append(Block("player", name, tag="OP" if name in r.ops else ""))
            if len(names) > MAX_PLAYERS_SHOWN:
                out.append(Block("more", f"+{len(names) - MAX_PLAYERS_SHOWN} more"))
    out += [section("Access"), kv("Whitelist", r.whitelist or "off"),
            kv("Operators and bans", f"{r.ops_count} ops | {r.banned_count} banned")]
    out.append(Block("buttons", buttons=(Button("Copy invite for friends", "square.and.arrow.up", "invite", r.name),)))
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
           bar("Memory", s.ram_percent / 100, f"{s.ram_used_gb:.1f} / {s.ram_total_gb:.0f} GB", "warn" if s.ram_percent >= 90 else ""),
           bar("Disk", disk_used, f"{s.disk_free_gb:.0f} GB free", "warn" if s.disk_free_gb < 10 else ""),
           kv("Network", f"up {fmt_rate(s.net_up_kbs)} | down {fmt_rate(s.net_down_kbs)}"),
           kv("Load", " ".join(f"{x:.1f}" for x in s.load))]
    if s.battery is not None:
        out.append(kv("Battery", f"{s.battery}%" + (" | on battery" if s.on_battery else " | plugged in"),
                      "warn" if s.on_battery and s.battery < 20 else ""))
    live = [r for r in snap.rows if r.state in ("running", "starting") and r.ram_gb is not None][:3]
    if live:
        out.append(section("Servers"))
        for r in live:
            out.append(kv(r.name, f"{r.ram_gb:.1f} GB" + (f" | {r.cpu:.0f}% CPU" if r.cpu is not None else ""), row_level(r)))
    return out


EVENT_LEVEL = {"start": "good", "join": "good", "stop": "off", "leave": "off", "kill": "bad", "crash": "bad", "alert": "warn",
               "backup": "busy", "vpn": "busy", "restart": "busy"}
EVENTS_SHOWN = 2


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
    out.append(section("Background"))
    agent = {"ok": ("running", "good"), "down": ("not running", "warn"), "missing": ("not installed", "off")}
    out.append(kv("Agent", *agent.get(snap.agent, ("checking...", ""))))
    if r:
        out.append(kv(f"Backup ({r.name})", f"{fmt_age(r.last_backup)} | {r.backups} kept" if r.last_backup is not None else "none yet"))
    return out


PREF_LABELS = (("menubar_count", "Show player count"), ("menubar", "Show icon with a server or VPN"), ("cats", "Cats"))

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
         "simulation-distance": "Simulation dist.", "spawn-protection": "Spawn protection", "player-idle-timeout": "Idle kick (min)",
         "white-list": "Whitelist", "online-mode": "Paid accounts only", "motd": "Message (MOTD)", "autostart": "Start at login",
         "keep_alive": "Restart after a crash", "autobackup": "Back up on stop", "backup_keep": "Backups to keep",
         "ram_gb": "Max RAM (GB)", "gc": "Garbage collector", "pvp": "PvP"}


def set_arg(server, key, value):
    """What a click on a setting carries: the server, the setting and the new value (menubar.perform splits it again)."""
    return f"{server}\t{key}\t{value}"


def setting_block(r, key):
    """One row of the editor: a switch, a stepper or plain text, or None when this server's version has no such setting."""
    s, val = settings_schema.BY_KEY.get(key), r.settings.get(key)
    if s is None or val is None:
        return None
    up = r.state in ("running", "starting")
    restart = up and (key in RESTART_KEYS or (s in settings_schema.PROPS and not s.live))
    label = SHORT.get(key, s.label.split(" (")[0]) + (" *" if restart and key not in READ_ONLY else "")
    if key in READ_ONLY:
        return kv(label, val or "-")
    if s.kind == "bool":
        on = val == "true"
        return Block("toggle", label, "on" if on else "off", tag=set_arg(r.name, key, "false" if on else "true"), action="set")
    if s.kind == "int" and val.lstrip("-").isdigit():
        n, lo, hi = int(val), s.min, s.max
        step = STEP.get(key) or (1 if (hi - lo) <= 64 else 5)
        return Block("stepper", label, val, buttons=(
            Button("-", "minus", "set", set_arg(r.name, key, max(lo, n - step)), enabled=n > lo),
            Button("+", "plus", "set", set_arg(r.name, key, min(hi, n + step)), enabled=n < hi)))
    if s.kind == "choice" and val in s.choices:
        i, k = s.choices.index(val), len(s.choices)
        return Block("stepper", label, val, buttons=(
            Button("<", "chevron.left", "set", set_arg(r.name, key, s.choices[(i - 1) % k])),
            Button(">", "chevron.right", "set", set_arg(r.name, key, s.choices[(i + 1) % k]))))
    return kv(label, val or "-")


def server_page(snap, r, sub=None, luck=None):
    if r is None:
        return [note("No servers yet", "Create one with: mc create <name>")]
    sub = sub if sub in SERVER_SUBS else "play"
    out = [Block("tabs", buttons=tuple(Button(SUB_TITLES[k], "", "sub", k, primary=(k == sub)) for k in SERVER_SUBS))]
    rows = [b for b in (setting_block(r, key) for key in EDITABLE[sub]) if b is not None]
    if not rows:
        return out + [note("Start the server once", "Its settings file is created the first time it starts")]
    out += rows
    starred = any(b.label.endswith(" *") for b in rows)
    if starred and r.state == "running":                       # the footnote becomes the button that does it (it asks first if people are on)
        out.append(Block("buttons", buttons=(Button("Restart to apply * changes", "arrow.clockwise", "restart", r.name,
                                                    enabled=not r.busy and not r.countdown),)))
    else:
        out.append(Block("hint", "Applied now where the game allows it." if r.state == "running" else
                         "Saved to the server's files; applied when it starts."))
        if sub == "access":                                    # the one tab with a free corner
            out += cat_block(luck, "free")
    return out


def settings_page(snap, r, luck=None):
    out = [section("Menu bar")]
    for key, label in PREF_LABELS:
        out.append(Block("toggle", label, "on" if snap.prefs.get(key, DEFAULT_PREFS[key]) else "off", tag=key))
    out.append(Block("hint", "The icon appears when a server or the VPN starts and leaves about 20 seconds after both are off."))
    return out + cat_block(luck, "free")


def build_page(page, snap, name=None, luck=None, sub=None):
    """The blocks of one page, for the server called `name` (or the default pick). `luck`: see cat_block. `sub`: which part of
    the Server settings page is open."""
    r = pick(snap, name)
    if page == "players":
        return players_page(snap, r, luck)
    if page == "network":
        return network_page(snap, r)
    if page == "system":
        return system_page(snap)
    if page == "activity":
        return activity_page(snap, r, luck)
    if page == "server":
        return server_page(snap, r, sub, luck)
    if page == "settings":
        return settings_page(snap, r, luck)
    return overview(snap, r, luck)


# ---------- layout and clicks ----------
HEIGHT = {"section": 26, "hero": 76, "kv": 24, "bar": 38, "spark": 38, "stepper": 30, "player": 28, "event": 22, "more": 22, "toggle": 30,
          "tabs": 38, "hint": 44, "note": 96, "cat": 78, "buttons": 46}
BUTTON_TOP, BUTTON_H, BUTTON_GAP = 8, 30, 8
CARD_PAD = 12
STEP_BTN, STEP_VALUE, STEP_GAP = 22, 64, 4      # a stepper is [ - ] value [ + ], flush with the card's right edge
TAB_GAP, TAB_H = 6, 26


@dataclass(frozen=True)
class Region:
    x: float
    y: float
    w: float
    h: float
    action: str          # "" = nothing happens (a disabled button)
    arg: str = ""


@dataclass(frozen=True)
class Placed:
    block: Block
    y: float
    h: float
    regions: tuple = ()


def layout(blocks, width=PAGE_W, height=PAGE_H):
    """([Placed], total height). The button row is pinned to the bottom of the page."""
    placed, y = [], 0
    for b in blocks:
        h = HEIGHT[b.kind]
        regions = ()
        if b.kind == "buttons":
            y = max(y, height - h)
            n = len(b.buttons)
            w = (width - BUTTON_GAP * (n - 1)) / n
            regions = tuple(Region(i * (w + BUTTON_GAP), y + BUTTON_TOP, w, BUTTON_H, bt.action if bt.enabled else "", bt.arg)
                            for i, bt in enumerate(b.buttons))
        elif b.kind == "kv" and b.copy:
            regions = (Region(0, y, width, h, "copy", b.copy),)
        elif b.kind == "toggle":
            regions = (Region(0, y, width, h, b.action or "toggle", b.tag),)
        elif b.kind == "stepper":
            minus, plus = b.buttons
            px = width - CARD_PAD - STEP_BTN
            mx = px - STEP_GAP - STEP_VALUE - STEP_GAP - STEP_BTN
            regions = (Region(mx, y + (h - STEP_BTN) / 2, STEP_BTN, STEP_BTN, minus.action if minus.enabled else "", minus.arg),
                       Region(px, y + (h - STEP_BTN) / 2, STEP_BTN, STEP_BTN, plus.action if plus.enabled else "", plus.arg))
        elif b.kind == "tabs":
            n = len(b.buttons)
            w = (width - TAB_GAP * (n - 1)) / n
            regions = tuple(Region(i * (w + TAB_GAP), y + 4, w, TAB_H, bt.action, bt.arg) for i, bt in enumerate(b.buttons))
        placed.append(Placed(b, y, h, regions))
        y += h
    return placed, y


def hit(placed, x, y):
    """The clickable region under (x, y), or None. A disabled button has a region with no action, so a click on it is swallowed."""
    for p in placed:
        for region in p.regions:
            if region.x <= x < region.x + region.w and region.y <= y < region.y + region.h:
                return region
    return None


def hit_regions(regions, x, y):
    for region in regions:
        if region.x <= x < region.x + region.w and region.y <= y < region.y + region.h:
            return region
    return None


CARD_KINDS = ("kv", "bar", "spark", "stepper", "player", "event", "more", "toggle")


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


def hotbar(f=None):
    """One slot per page, like the hotbar in the game, spanning exactly the width of the cards below. Clicking a slot opens its page."""
    f = f or FRAME
    n = len(PAGES)
    w = (PAGE_W - (n - 1) * SLOT_GAP) / n
    return tuple(Region(PAGE_X + i * (w + SLOT_GAP), f.hotbar_y, w, SLOT_H, "page", name) for i, name in enumerate(PAGES))


FOOTER_LABELS = ("Open Dashboard", "Quit")
FOOTER_WIDTHS = (132, 64)


def footer(server=""):
    """The two quiet text actions at the bottom, relative to the footer's own top left corner: the dashboard on the left, Quit on the
    right. Each region is wider than its words so there is room for the pressed state; the words sit PAD in, level with the cards' text."""
    dashboard, quit_ = FOOTER_WIDTHS
    return (Region(PAGE_X, 0, dashboard, FOOT_H, "dashboard", server), Region(PAGE_X + PAGE_W - quit_, 0, quit_, FOOT_H, "quit"))


@dataclass(frozen=True)
class Chip:
    region: Region
    label: str
    level: str
    on: bool


OVERFLOW_W = 36


def chip_text(name):
    return name if len(name) <= 10 else name[:9] + "..."


def chip_width(name):
    return 36 + 7 * len(chip_text(name))               # the dot, the padding and an estimate of the text (a little generous: "modded" is wide)


def server_chips(rows, selected, f=None, width=PAGE_W):
    """One chip per server on a row that starts at the page margin, the selected one lit. When they don't all fit the row keeps the selected one and its
    neighbours, and a last chip "+N" picks the next server in turn, so every server can be reached."""
    names = [r.name for r in rows]
    if not names:
        return ()
    k = len(names)
    widths = [chip_width(n) for n in names]
    sel = names.index(selected) if selected in names else 0

    def span(lo, hi):                                  # width of the chips lo..hi inclusive
        return sum(widths[lo:hi + 1]) + CHIP_GAP * (hi - lo)
    lo, hi, more = 0, k - 1, 0
    if span(0, k - 1) > width:
        room = width - OVERFLOW_W - CHIP_GAP
        lo = hi = sel
        while True:
            grew = False
            if hi + 1 < k and span(lo, hi + 1) <= room:
                hi, grew = hi + 1, True
            if lo > 0 and span(lo - 1, hi) <= room:
                lo, grew = lo - 1, True
            if not grew:
                break
        more = k - (hi - lo + 1)
    x = PAGE_X
    y = (f or FRAME_MULTI).chips_y
    chips = []
    for i in range(lo, hi + 1):
        r = rows[i]
        chips.append(Chip(Region(x, y, widths[i], CHIP_H, "server", r.name), chip_text(r.name), row_level(r), i == sel))
        x += widths[i] + CHIP_GAP
    if more:
        chips.append(Chip(Region(x, y, OVERFLOW_W, CHIP_H, "server", names[(sel + 1) % k]), f"+{more}", "", False))
    return tuple(chips)

