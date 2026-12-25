"""`mc health`: one traffic-light report for a server ("is it healthy, and if not, what do I do"), and `mc sysinfo`.

Every check is an `Item` with a level: ok (green), warn (yellow), bad (red) or note (just worth knowing, never counted). The verdict
counts warn and bad. Nothing here changes anything; the Mac is only read. Thresholds match `alerts.py` (15 TPS, 90 % of the RAM, 5 GB disk).
"""
import platform as pyplatform
import re
import shutil
import subprocess
import time
from dataclasses import dataclass

import psutil

from . import alerts, backups, events, game, metrics, moddoctor, mods, network, platform, provision
from . import container as dk
from .core import ROOT, Fail
from .resources import TICK_RE

OK, WARN, BAD, NOTE = "ok", "warn", "bad", "note"
TPS_WARN = 19.0                       # below this the game is noticeably behind; alerts.LAG_TPS (15) is the red line
BEHIND_WINDOW = 600                   # seconds of log the "Can't keep up" count looks at
BEHIND_RE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)[^\]]*\][^:\n]*: Can't keep up! .*?(\d+)\s*ms or (\d+) ticks? behind")
SPARK_TPS_RE = re.compile(r"TPS from last[^:\n]*:\s*(.*)", re.S)
MARK = {OK: "[ok]", WARN: "[!]", BAD: "[x]", NOTE: "[i]"}
ORDER = {BAD: 0, WARN: 1, NOTE: 2, OK: 3}


@dataclass
class Item:
    group: str
    level: str
    message: str
    fix: str = ""

    def as_check(self):
        return network.Check(self.group, self.level in (OK, NOTE), self.message, self.fix)


# ---------- reading TPS: the first source that answers ----------
def parse_tick_query(text):
    """(mspt, tps) from `tick query`, else None."""
    m = TICK_RE.search(text or "")
    if not m:
        return None
    mspt = float(m.group(1))
    return mspt, (min(20.0, 1000.0 / mspt) if mspt > 0 else 20.0)


def parse_spark(text):
    """The 1-minute TPS (else the first number) from `spark tps`, else None. Spark marks values over 20 with a star."""
    m = SPARK_TPS_RE.search(text or "")
    nums = re.findall(r"(\d+(?:\.\d+)?)", m.group(1)) if m else []
    if not nums:
        return None
    return min(20.0, float(nums[2] if len(nums) >= 3 else nums[0]))


def behind_events(log_text, now=None):
    """How many "Can't keep up!" lines the last BEHIND_WINDOW seconds of this log hold, and the worst delay in ms. The log's times
    are clock times without a date, so the distance is measured round the clock."""
    now = now or time.time()
    lt = time.localtime(now)
    now_s = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
    count, worst = 0, 0
    for line in (log_text or "").splitlines():
        m = BEHIND_RE.match(line)
        if not m:
            continue
        at = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if (now_s - at) % 86400 <= BEHIND_WINDOW:
            count += 1
            worst = max(worst, int(m.group(4)))
    return count, worst


def tick_items(s, now=None):
    """The TPS / tick-time checks of a RUNNING server."""
    g = "Speed"
    try:
        tq = parse_tick_query(s.run("tick query"))
    except Fail:
        tq = None
    if tq:
        mspt, tps = tq
        level = BAD if tps < alerts.LAG_TPS else WARN if tps < TPS_WARN else OK
        fix = "" if level == OK else "Pre-generate the world (mc pregen start), lower the view distance (mc set view-distance 8) or run mc tune."
        return [Item(g, level, f"{tps:.1f} TPS ({mspt:.1f} ms per tick; 50 ms is the limit)", fix)]
    if s.has_mod("spark"):
        try:
            tps = parse_spark(s.run("spark tps"))
        except Fail:
            tps = None
        if tps is not None:
            level = BAD if tps < alerts.LAG_TPS else WARN if tps < TPS_WARN else OK
            return [Item(g, level, f"{tps:.1f} TPS (from spark, last minute)",
                         "" if level == OK else "Run: mc tune")]
    try:
        count, worst = behind_events(game.tail_text(s.log_path), now)
    except OSError:
        count, worst = 0, 0
    if count:
        level = BAD if count >= 5 else WARN
        return [Item(g, level, f"The server said \"can't keep up\" {count} time(s) in the last 10 minutes (worst: {worst} ms behind)",
                     "Run: mc tune   (this server can't tell its tick time: tick query and spark both gave no answer)")]
    return [Item(g, NOTE, "Tick time can't be read from this server (no 'tick query', no spark); no \"can't keep up\" lines in the last 10 minutes")]


# ---------- the other groups ----------
def memory_items(s):
    g = "Memory"
    out = []
    pid = s.java_pid()
    if pid:
        try:
            rss = psutil.Process(pid).memory_info().rss / 2**30
            allowed = s.inst.ram_gb
            frac = rss / allowed if allowed else 0
            level = BAD if frac > 1.25 else WARN if frac > alerts.RAM_FRACTION else OK
            out.append(Item(g, level, f"Java uses {rss:.1f} GB of the {allowed} GB it may have",
                            "" if level == OK else f"Give it more: mc -s {s.name} set ram_gb {allowed + 2}"))
        except psutil.Error:
            pass
    try:
        swap = psutil.swap_memory()
        if swap.total and swap.percent > 50:
            out.append(Item(g, WARN, f"The Mac is using {swap.percent:.0f}% of its swap: it ran out of memory for everything at once",
                            "Close other apps, or lower this server's RAM (mc set ram_gb)"))
    except (OSError, psutil.Error):
        pass
    if platform.IS_MAC:
        free_pct = platform.memory_pressure_free_percent()
        if free_pct is not None and free_pct < 10:
            out.append(Item(g, WARN if free_pct >= 5 else BAD, f"macOS memory pressure is high ({free_pct}% free)",
                            "Close other apps, or lower this server's RAM (mc set ram_gb)"))
    return out


def storage_items(s, now=None):
    g = "Storage"
    free = shutil.disk_usage(s.dir).free / 2**30
    level = BAD if free < alerts.DISK_GB else WARN if free < 15 else OK
    out = [Item(g, level, f"{free:.0f} GB free on the disk", "" if level == OK else "Free some space (mc backup list shows the old backups)")]
    try:
        world = backups.world_bytes(s) / 2**20
        out.append(Item(g, NOTE, f"The world is {world:,.0f} MB"))
    except OSError:
        pass
    return out


def stability_items(s, now=None):
    g = "Stability"
    now = now or time.time()
    crashes = [e for e in events.recent(200, server=s.name, kinds={"crash"}) if now - e["ts"] < 86400]
    if not crashes:
        return [Item(g, OK, "No crashes in the last 24 hours")]
    level = BAD if len(crashes) >= 3 else WARN
    return [Item(g, level, f"{len(crashes)} crash(es) in the last 24 hours; the last: {crashes[-1]['text']}", f"mc -s {s.name} crash")]


def upkeep_items(s, now=None, online=False):
    g = "Upkeep"
    now = now or time.time()
    out = []
    found = backups.list_backups(s)
    sched = (s.inst.schedules or {}).get("backup_every")
    if not found:
        out.append(Item(g, WARN, "There is no backup of this world", f"mc -s {s.name} backup"))
    else:
        newest = found[0]
        age = now - newest.stat().st_mtime
        st = backups.status(newest)
        limit = (sched * 2) if isinstance(sched, (int, float)) and sched > 0 else 7 * 86400
        if st == "corrupt":
            out.append(Item(g, BAD, f"The newest backup ({newest.name}) failed its check", f"mc -s {s.name} backup"))
        elif age > limit:
            out.append(Item(g, WARN, f"The newest backup is {age / 86400:.1f} days old" + ("" if sched else " and no schedule is set"),
                            f"mc -s {s.name} schedule backup 6h"))
        else:
            out.append(Item(g, OK, f"The newest backup is {max(age, 0) / 3600:.0f} h old" + (f" ({st})" if st != "verified" else " (verified)")))
    if s.loader_info.content:
        try:
            bad = moddoctor.problems(moddoctor.check(s))
        except Exception:                                           # noqa: BLE001 - a jar that can't be read is no reason to stop
            bad = []
        if bad:
            out.append(Item(g, WARN, f"{len(bad)} mod problem(s), e.g. {bad[0].message}", f"mc -s {s.name} stop, then: mc fix all"))
        if online:
            try:
                n = len(mods.updates_available(s))
                out.append(Item(g, WARN if n else OK, f"{n} mod update(s) waiting" if n else "Every mod is up to date",
                                f"mc -s {s.name} mods update" if n else ""))
            except Fail as e:
                out.append(Item(g, NOTE, f"Mod updates couldn't be checked: {e}"))
    return out


def security_items(s):
    g = "Security"
    props = s.props()
    out = []
    offline = props.get("online-mode") == "false"
    if offline:
        easy = s.has_mod("easyauth")
        out.append(Item(g, OK if easy else BAD, "Offline mode, protected by EasyAuth logins" if easy
                        else "Offline mode WITHOUT a login mod: anyone can join as an op's name", "" if easy else "mc mods add easyauth"))
    if props.get("white-list") == "true":
        out.append(Item(g, OK, "The whitelist is on"))
    else:
        out.append(Item(g, WARN if offline else NOTE, "The whitelist is off: anyone with the address can join", "mc whitelist on"))
    if props.get("enable-rcon") == "true":
        out.append(Item(g, OK if len(props.get("rcon.password", "")) >= 20 else BAD,
                        "The console password is strong" if len(props.get("rcon.password", "")) >= 20 else "The console (RCON) password is missing or short",
                        "" if len(props.get("rcon.password", "")) >= 20 else f"mc -s {s.name} start (mc makes a new one)"))
    return out


def report(s, now=None, online=False):
    """[Item] for one server, worst first within each group order. `online=True` also asks Modrinth about mod updates."""
    out = []
    state = s.state()
    if state in ("running", "starting"):
        if state == "running":
            out += _safe(tick_items, s, now)
        else:
            out.append(Item("Speed", NOTE, "The server is still starting"))
        out += _safe(memory_items, s)
    elif state == "crashed":
        out.append(Item("Speed", BAD, "The server crashed and is not running", f"mc -s {s.name} crash"))
    else:
        out.append(Item("Speed", NOTE, "The server is stopped, so speed and memory can't be read"))
    out += _safe(storage_items, s, now)
    out += _safe(stability_items, s, now)
    out += _safe(upkeep_items, s, now, online)
    out += _safe(security_items, s)
    return out


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:                                           # noqa: BLE001 - one check failing is a line, not a crash
        return [Item(fn.__name__.replace("_items", "").capitalize(), NOTE, f"couldn't be checked: {type(e).__name__}: {e}")]


def verdict(items):
    """('healthy' | 'needs attention (N)' | 'problem (N)', level) counting only warn and bad items."""
    bad = sum(i.level == BAD for i in items)
    warn = sum(i.level == WARN for i in items)
    if bad:
        return f"problem ({bad + warn})", BAD
    if warn:
        return f"needs attention ({warn})", WARN
    return "healthy", OK


def lines(items):
    """Plain ASCII rows for a terminal or dialog: (level, text), grouped, with a '->' row under any item that has a fix."""
    out, group = [], None
    for i in items:
        if i.group != group:
            group = i.group
            out.append((NOTE, f"== {group} =="))
        out.append((i.level, f"{MARK[i.level]} {i.message}"))
        if i.fix:
            out.append((i.level, f"      -> {i.fix}"))
    return out


def sparklines(s, seconds=3600):
    """{label: sparkline text} for the last hour of this server's tick time and RAM, from the agent's history ({} without one)."""
    rows = metrics.recent(seconds)
    out = {}
    for label, key in (("tick time (ms)", "mspt"), ("RAM (GB)", "ram"), ("players", "players")):
        vals = metrics.series("server", key, seconds, server=s.name, points=40, rows=rows)
        if vals:
            out[label] = f"{metrics.spark(vals, 40)}  now {vals[-1]:.1f}"
    return out


# ---------- mc sysinfo ----------
def _cpu_name():
    return platform.cpu_name()


def mc_version():
    """`git describe` when this folder is a git checkout, else 'unknown'."""
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "describe", "--always", "--dirty"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def sysinfo(servers, show_ip=False):
    """Rows (label, value) about this machine and the servers. The Wi-Fi address appears only with show_ip, or in the form
    network.display_address allows (hidden mode never shows it)."""
    mem = psutil.virtual_memory()
    disk = shutil.disk_usage(ROOT)
    rows = [("System", f"{pyplatform.system()} {pyplatform.mac_ver()[0] if platform.IS_MAC else pyplatform.release()} ({pyplatform.machine()})"),
            ("CPU", f"{_cpu_name()}, {psutil.cpu_count(logical=False) or psutil.cpu_count()} cores ({psutil.cpu_count()} threads)"),
            ("Memory", f"{mem.total / 2**30:.0f} GB, {mem.percent:.0f}% in use"),
            ("Disk", f"{disk.free / 2**30:.0f} GB free of {disk.total / 2**30:.0f} GB")]
    try:
        battery = psutil.sensors_battery()
    except (OSError, psutil.Error):
        battery = None
    if battery is not None:
        rows.append(("Power", f"battery {battery.percent:.0f}%, " + ("plugged in" if battery.power_plugged else "on battery")))
    for note in platform.power_notes():
        rows.append(("Power note", note))
    javas = provision.installed_javas()
    rows.append(("Java (mc's own)", ", ".join(f"{major}" for major in sorted(javas)) or "none downloaded yet"))
    if not platform.IS_WIN:                              # Windows runs servers without tmux (winrunner.py)
        found = shutil.which(platform.tmux_path())
        tmux = subprocess.run([found, "-V"], capture_output=True, text=True).stdout.strip() if found else "not installed"
        rows.append(("tmux", tmux or "unknown"))
    docker = "not installed" if not dk.docker_path() else "running" if dk.available() else "installed, not running"
    rows.append(("Docker", docker))
    rows.append(("mc", mc_version()))
    if show_ip:
        rows.append(("Wi-Fi address", platform.lan_ip()))
    rows.append(("Mac VPN", "on" if platform.vpn_active() else "off"))
    for s in servers:
        inst = s.inst
        rows.append((f"Server {s.name}", f"{inst.mc_version} {inst.loader} | Java {inst.java_major} | {inst.ram_gb} GB | {inst.gc or 'default'} GC | "
                     f"{inst.runtime} | {s.state()}"))
        for a in [network.display_address(s)]:
            rows.append((f"  join {s.name}", " | ".join(x for x in (a["wifi"], a["internet"], a["note"]) if x) or "nowhere yet"))
    return rows


def sysinfo_lines(servers, show_ip=False):
    return [f"{label + ':':<18}{value}" for label, value in sysinfo(servers, show_ip)]
