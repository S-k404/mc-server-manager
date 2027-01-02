"""Moderation that works with the server running or stopped: bans (also for a while), IP bans, a blocklist of names, access modes.

A RUNNING server is told through the console; a STOPPED one has its list files edited in the exact format vanilla writes
(`created` / `expires` as `yyyy-MM-dd HH:mm:ss Z`), and vanilla itself drops a ban whose `expires` has passed. A temporary ban of a
running server is a normal ban plus a note in `.mc/tempbans.json`; `sweep` (the agent each pass, and every start) pardons it when
its time is up. Names are checked by `players.valid_name` before they reach a console.
"""
import ipaddress
import json
import re
import time
from datetime import datetime

from . import events, players, share
from .atomic import write_atomic, write_json_atomic
from .core import Busy, Fail, die, info, ok, warn
from .speedtest import LOGIN_RE

DURATION_RE = re.compile(r"^(\d+)\s*([smhdw])$", re.I)
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
FOREVER = ("forever", "perm", "permanent", "never")
MIN_BAN, MAX_BAN = 30, 3650 * 86400
VANILLA_TIME = "%Y-%m-%d %H:%M:%S %z"
BLOCK_MAX, BLOCK_PATTERN_MAX = 100, 200
IMPORT_MAX_BYTES, IMPORT_MAX_NAMES = 100_000, 200


# ---------- durations and vanilla's time format ----------
def looks_like_duration(text):
    return bool(DURATION_RE.match((text or "").strip())) or (text or "").strip().lower() in FOREVER


def parse_duration(text):
    """'3d', '90m', '2w' -> seconds; 'forever' -> None. Between 30 seconds and ten years."""
    t = str(text).strip().lower()
    if t in FOREVER:
        return None
    m = DURATION_RE.match(t)
    if not m:
        die("Use a duration like 30m, 6h, 3d or 2w, or 'forever'.")
    secs = int(m.group(1)) * UNITS[m.group(2).lower()]
    if not MIN_BAN <= secs <= MAX_BAN:
        die("A ban lasts between 30 seconds and ten years.")
    return secs


def stamp(ts=None):
    """A time the way vanilla writes it in its lists: 2026-10-09 18:30:00 +0530."""
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().strftime(VANILLA_TIME)


def parse_stamp(text):
    """Seconds since 1970 for a vanilla time, None for 'forever' or anything unreadable."""
    try:
        return datetime.strptime(str(text).strip(), VANILLA_TIME).timestamp()
    except ValueError:
        return None


def left(seconds):
    seconds = int(seconds)
    for unit, size in (("week", 7 * 86400), ("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = round(seconds / size)
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{seconds} seconds"


def _starting(s):
    if s.up() and not s.accepting():
        die(f"'{s.name}' is still starting. Wait until it is up (mc status), then try again.")


# ---------- temp-ban notes ----------
def _tempbans_path(s):
    return s.state_dir / "tempbans.json"


def tempbans(s):
    """[{'name', 'until'}] for the bans of a running server that are to end by themselves."""
    try:
        data = json.loads(_tempbans_path(s).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("until"), (int, float))] \
        if isinstance(data, list) else []


def _save_tempbans(s, items):
    s.state_dir.mkdir(exist_ok=True)
    if items:
        write_json_atomic(_tempbans_path(s), items)
    else:
        _tempbans_path(s).unlink(missing_ok=True)


def _remember(s, name, until):
    _save_tempbans(s, [e for e in tempbans(s) if not players._same(e["name"], name)] + [{"name": name, "until": until}])


def _forget(s, name):
    _save_tempbans(s, [e for e in tempbans(s) if not players._same(e["name"], name)])


# ---------- bans of players ----------
def _drop(entries, name=None, uuid=None):
    """(kept, dropped) for a list file: entries with this name (any capitals) or this UUID are dropped."""
    kept, dropped = [], []
    for e in entries:
        hit = (name is not None and players._same(e.get("name"), name)) or (uuid is not None and e.get("uuid") == uuid)
        (dropped if hit else kept).append(e)
    return kept, dropped


def ban(s, name, duration=None, reason=""):
    """Ban `name`, for good or for `duration` ('3d', seconds, or None). Works while the server is stopped."""
    players.valid_name(name)
    seconds = parse_duration(duration) if isinstance(duration, str) else duration
    reason = players.clean_text(reason)
    name = players.canonical(s, name)
    _starting(s)
    if s.accepting():
        s.run_and_show(f"ban {name} {reason}".strip())
        if seconds:
            with s.op_lock("editing the ban list"):
                _remember(s, name, time.time() + seconds)
            ok(f"{name} is banned for {left(seconds)}.")
            from .agent import agent_installed
            if not agent_installed():
                warn("A ban that ends by itself is lifted by the background agent: mc agent install   (or when the server next starts)")
        else:
            with s.op_lock("editing the ban list"):
                _forget(s, name)
        return
    name, uid = players.uuid_for(s, name)
    now = time.time()
    entry = {"uuid": uid, "name": name, "created": stamp(now), "source": "mc",
             "expires": stamp(now + seconds) if seconds else "forever", "reason": reason or "Banned by an operator."}
    with s.op_lock("editing the ban list"):
        kept, found = _drop(players._entries(s, "banned-players.json"), name, uid)
        write_json_atomic(s.dir / "banned-players.json", kept + [entry])
        _forget(s, name)
    ok(f"{'Updated the ban of' if found else 'Banned'} {name}" + (f" for {left(seconds)}" if seconds else "") +
       " (the server is stopped: it is in the ban list for when it starts).")


def unban(s, name):
    players.valid_name(name)
    name = players.canonical(s, name)
    _starting(s)
    if s.accepting():
        s.run_and_show(f"pardon {name}")
        with s.op_lock("editing the ban list"):
            _forget(s, name)
        return
    with s.op_lock("editing the ban list"):
        kept, found = _drop(players._entries(s, "banned-players.json"), name)
        if found:
            write_json_atomic(s.dir / "banned-players.json", kept)
        _forget(s, name)
    ok(f"Unbanned {name}.") if found else info(f"{name} is not banned.")


def sweep(s, now=None):
    """Lift the temporary bans whose time is up. Returns the names. Safe to call at any moment: a busy server is skipped."""
    items = tempbans(s)
    now = now or time.time()
    due = [e for e in items if e["until"] <= now]
    if not due:
        return []
    done = []
    try:
        with s.op_lock("lifting bans", wait=0):
            for e in due:
                if s.up():
                    if not s.accepting():
                        continue                                # starting: next pass
                    players.valid_name(e["name"])
                    s.run(f"pardon {e['name']}")
                else:
                    kept, _ = _drop(players._entries(s, "banned-players.json"), e["name"])
                    write_json_atomic(s.dir / "banned-players.json", kept)
                done.append(e["name"])
                events.add(s.name, "info", f"the temporary ban of {e['name']} ended")
            _save_tempbans(s, [e for e in tempbans(s) if e["name"] not in done])
    except Busy:
        return []                                               # somebody is working on this server: the next pass
    return done


def ban_rows(s, now=None):
    """[(name, reason, how long is left or 'forever')] for the ban list; a stopped server's own `expires` and a running one's notes both count."""
    now = now or time.time()
    notes = {e["name"].lower(): e["until"] for e in tempbans(s)}
    rows = []
    for e in players._entries(s, "banned-players.json"):
        name = e.get("name", "?")
        until = parse_stamp(e.get("expires", "")) if e.get("expires", "forever") != "forever" else None
        until = until or notes.get(str(name).lower())
        if until is not None and until <= now:
            continue                                            # over; vanilla drops it, the sweep will too
        rows.append((name, e.get("reason", ""), "forever" if until is None else left(until - now) + " left"))
    return rows


def ban_lines(s, now=None):
    """Plain text rows for the ban list (players with how long is left, then addresses): what a dialog shows. [] when nobody is banned."""
    rows = [f"{name}  |  {until}  |  {reason or '(no reason)'}" for name, reason, until in ban_rows(s, now)]
    return rows + [f"{ip}  |  address  |  {reason or '(no reason)'}  |  {created}" for ip, reason, created in banned_ips(s)]


# ---------- bans of addresses ----------
def ip_of(s, name):
    """The address a player last logged in from (the server's own login line), else None."""
    from .game import tail_text
    found = None
    if s.log_path.exists():
        for m in LOGIN_RE.finditer(tail_text(s.log_path, 4 * 1024 * 1024)):
            if m.group("name").lower() == name.lower():
                found = m.group("ip")
    return found


def check_ip(text):
    try:
        ip = ipaddress.ip_address(str(text).strip())
    except ValueError:
        die(f"'{text}' is not an IP address.")
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        die(f"Banning {ip} would lock out everyone who arrives the way it does. Ban a player instead: mc ban NAME")
    return str(ip)


def ban_ip(s, target, reason=""):
    """Ban an address, or the address a named player last came from. Refused in hidden mode: there everybody arrives from the forwarder."""
    if share.mode() == "hidden":
        die("IP bans are off in hidden mode: every player arrives from the forwarder's address, so one ban would lock out everyone. "
            "Ban the player instead: mc ban NAME")
    reason = players.clean_text(reason)
    if re.match(r"^[0-9a-fA-F:.]+$", target or "") and (":" in target or "." in target):
        ip = check_ip(target)
    else:
        players.valid_name(target)
        found = ip_of(s, target)
        if not found:
            die(f"mc has no recorded address for {target}. Ban the address itself: mc ban-ip 1.2.3.4")
        ip = check_ip(found)
    from . import relay                          # imported here: only this function needs it
    if relay.setting(s) == "on":
        warn(relay.NO_IP_BANS)
    _starting(s)
    if s.accepting():
        s.run_and_show(f"ban-ip {ip} {reason}".strip())
        return ip
    entry = {"ip": ip, "created": stamp(), "source": "mc", "expires": "forever", "reason": reason or "Banned by an operator."}
    with s.op_lock("editing the ban list"):
        kept = [e for e in players._entries(s, "banned-ips.json") if e.get("ip") != ip]
        write_json_atomic(s.dir / "banned-ips.json", kept + [entry])
    ok(f"Banned {ip} (the server is stopped: it is in the list for when it starts).")
    return ip


def unban_ip(s, ip):
    ip = check_ip(ip)
    _starting(s)
    if s.accepting():
        s.run_and_show(f"pardon-ip {ip}")
        return
    with s.op_lock("editing the ban list"):
        entries = players._entries(s, "banned-ips.json")
        kept = [e for e in entries if e.get("ip") != ip]
        if len(kept) != len(entries):
            write_json_atomic(s.dir / "banned-ips.json", kept)
    ok(f"Unbanned {ip}.") if len(kept) != len(entries) else info(f"{ip} is not banned.")


def banned_ips(s):
    return [(e.get("ip", "?"), e.get("reason", ""), e.get("created", "")) for e in players._entries(s, "banned-ips.json")]


# ---------- names that may not join ----------
def _blocklist_path(s):
    return s.state_dir / "blocklist.json"


def blocklist(s):
    try:
        data = json.loads(_blocklist_path(s).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []


def block_add(s, pattern):
    pattern = (pattern or "").strip()
    if not pattern or len(pattern) > BLOCK_PATTERN_MAX:
        die(f"Give a pattern of 1 to {BLOCK_PATTERN_MAX} characters, e.g. mc blocklist add '^admin'")
    try:
        re.compile(pattern, re.I)
    except re.error as e:
        die(f"That isn't a valid pattern: {e}")
    items = blocklist(s)
    if pattern in items:
        return info(f"'{pattern}' is already on the blocklist.")
    if len(items) >= BLOCK_MAX:
        die(f"The blocklist holds {BLOCK_MAX} patterns at most.")
    s.state_dir.mkdir(exist_ok=True)
    write_json_atomic(_blocklist_path(s), items + [pattern])
    ok(f"Names matching '{pattern}' are blocked on '{s.name}'.")
    from .agent import agent_installed
    if not agent_installed():
        warn("The background agent keeps watch for them: mc agent install")


def block_remove(s, pattern):
    items = blocklist(s)
    if pattern not in items:
        die(f"'{pattern}' is not on the blocklist (see: mc blocklist list)")
    write_json_atomic(_blocklist_path(s), [p for p in items if p != pattern])
    ok(f"Removed '{pattern}' from the blocklist.")


def blocked_by(s, name):
    """The first pattern a player name matches, else None."""
    for pattern in blocklist(s):
        try:
            if re.search(pattern, name, re.I):
                return pattern
        except re.error:
            continue
    return None


def enforce(s, name, say=None):
    """A player just joined: ban a blocked name (the ban also kicks). Returns the pattern or None."""
    try:
        players.valid_name(name)                         # first: at most 16 letters, so no pattern is ever run on something long
    except Fail:
        return None                                      # a name that can't be written into a console command is left to the server
    pattern = blocked_by(s, name)
    if not pattern:
        return None
    if not s.accepting():
        return None
    s.run(f"ban {name} Blocked name")
    events.add(s.name, "alert", f"{name} matched the blocklist ('{pattern}') and was banned")
    if say:
        say("alert", s.name, f"{name} matched the blocklist ('{pattern}') and was banned")
    return pattern


# ---------- whitelist files ----------
def whitelist_import(s, path):
    """One name per line (# comments and blank lines are skipped). Bad lines are listed, not fatal. Returns (added, bad)."""
    from pathlib import Path
    p = Path(path).expanduser()
    if not p.is_file():
        die(f"No such file: {path}")
    if p.stat().st_size > IMPORT_MAX_BYTES:
        die("That file is too big for a name list (100 KB at most).")
    good, bad, seen = [], [], set()
    for n, raw in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not players.NAME_RE.match(line):
            bad.append(f"line {n}: {line[:40]!r}")
        elif line.lower() not in seen:
            seen.add(line.lower())
            good.append(line)
    if len(good) > IMPORT_MAX_NAMES:
        die(f"That is {len(good)} names; {IMPORT_MAX_NAMES} at most in one go.")
    if good:
        players.whitelist_add(s, good)
    for b in bad:
        warn(f"Skipped {b}: not a player name (letters, digits and _, up to 16).")
    return good, bad


def whitelist_export(s, path=None):
    """The whitelist's names, one per line, sorted. Written to `path` when given. Returns the text."""
    names = sorted({e["name"] for e in players._entries(s, "whitelist.json") if isinstance(e.get("name"), str)}, key=str.lower)
    text = "".join(n + "\n" for n in names)
    if path:
        from pathlib import Path
        write_atomic(Path(path).expanduser(), text)
    return text


# ---------- access modes ----------
MAINTENANCE_TAG = "[maintenance] "


def _access_path(s):
    return s.state_dir / "access.json"


def access_mode(s):
    """'maintenance', 'whitelist' or 'open'."""
    try:
        if json.loads(_access_path(s).read_text(encoding="utf-8", errors="replace")).get("mode") == "maintenance":
            return "maintenance"
    except (OSError, ValueError, AttributeError):
        pass
    return "whitelist" if s.prop("white-list") == "true" else "open"


def set_access(s, mode):
    """open: anyone; whitelist: only listed names; maintenance: whitelist on, everyone who is not an operator is sent away, and the
    server list says so. Leaving maintenance puts the server list text back. Returns a note when a restart is needed."""
    if mode not in ("open", "whitelist", "maintenance"):
        die("Use: mc access open | whitelist | maintenance")
    note = ""
    motd = s.prop("motd")
    was = access_mode(s) == "maintenance"
    with s.op_lock("changing access"):
        if mode == "maintenance":
            if not was:
                s.state_dir.mkdir(exist_ok=True)
                write_json_atomic(_access_path(s), {"mode": "maintenance", "white-list": s.prop("white-list") or "false", "motd": motd})
            if not motd.startswith(MAINTENANCE_TAG):
                s.set_prop("motd", MAINTENANCE_TAG + motd)
                note = "The server list shows [maintenance] after the next restart."
            players.whitelist_enabled(s, True)
        else:
            if was:
                if motd.startswith(MAINTENANCE_TAG):
                    s.set_prop("motd", motd[len(MAINTENANCE_TAG):] or "A Minecraft Server")
                    note = "The server list loses [maintenance] after the next restart."
                _access_path(s).unlink(missing_ok=True)
            players.whitelist_enabled(s, mode == "whitelist")
    ok(f"'{s.name}' access: {mode}")
    if mode == "maintenance" and s.accepting():
        ops = {str(e.get("name", "")).lower() for e in players._entries(s, "ops.json")}
        for name in players.online(s):
            if name.lower() not in ops:
                players.kick(s, name, "The server is in maintenance. Come back later.")
    if note:
        info("  " + note)
    return note
