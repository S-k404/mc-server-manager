"""Background agent: autostart, crash restarts, schedules, notifications.

Runs as a launchd LaunchAgent (`mc agent install`) and loops every TICK seconds. Everything it does
is driven by fields in each server's instance.json (autostart, keep_alive, schedules), so the CLI
and dashboard configure it simply by changing settings.
"""
import contextlib
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import psutil

from . import alerts, backups, countdown, events, game, idle, metrics, moderation, platform, relay, repair, servers, share, voice, vpn
from . import container as dk
from .atomic import append_log, write_atomic, write_json_atomic
from .core import ROOT, Busy, Fail, all_servers, die, info, ok, save_setting, session_names, setting, warn

TICK = 30
IDLE_TICK = 120   # nothing running, nothing wanted running, no VPN to keep up: no need to look every 30 s
STALE_AFTER = IDLE_TICK + 2 * TICK    # a heartbeat older than this: the agent is not checking in (the CLI and the Overview use it)
PASS_TIMEOUT = 3600                   # one pass that takes longer than this is abandoned (a hung docker/ssh/network call)
BACKUP_RETRY = 30 * 60                # after a failed scheduled backup, the next try comes this much later
HOLD_WARN_HOURS = 12                  # mc doctor says so when the development hold has been on this long
LOG_MAX = 1_000_000                   # agent.log is rotated at 1 MB (three old ones kept)
LABEL = "local.mcctl.agent"
# Before this tool was published its launchd job was named after the login (com.<login>.mc-agent). An agent still
# installed under that name is stopped and removed by install/uninstall, so a Mac never ends up with two.
LEGACY_LABELS = (f"com.{Path.home().name}.mc-agent",)
LAUNCH_DIR = Path.home() / "Library" / "LaunchAgents"
PLIST = LAUNCH_DIR / f"{LABEL}.plist"
UNIT_NAME = "mc-agent.service"
UNIT = Path.home() / ".config" / "systemd" / "user" / UNIT_NAME
STATE_FILE = ROOT / ".mc-agent.json"
LOG_FILE = ROOT / "logs" / "agent.log"
CHANGES_LOG = ROOT / "logs" / "agent-changes.log"
MAX_CRASHES = 3                      # within CRASH_WINDOW -> stop restarting
CRASH_WINDOW = 15 * 60


# ---------- schedules ----------
def parse_every(text):
    """'6h', '90m', '1d' -> seconds."""
    m = re.fullmatch(r"(\d+)\s*([mhd])", text.strip().lower())
    if not m:
        die("Use a duration like 30m, 6h or 1d.")
    n, unit = int(m.group(1)), m.group(2)
    secs = n * {"m": 60, "h": 3600, "d": 86400}[unit]
    if secs < 600:
        die("Backups more often than every 10 minutes would just fill the disk.")
    return secs


def parse_at(text):
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text.strip())
    if not m:
        die("Use a 24-hour time like 05:00.")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def describe(schedules):
    out = []
    if schedules.get("backup_every"):
        out.append(f"backup every {fmt_secs(schedules['backup_every'])}")
    if schedules.get("restart_at"):
        out.append(f"restart daily at {schedules['restart_at']}")
    return out


def fmt_secs(s):
    return f"{s // 86400}d" if s % 86400 == 0 else f"{s // 3600}h" if s % 3600 == 0 else f"{s // 60}m"


def set_schedule(s, kind, value):
    sched = dict(s.inst.schedules)
    if kind == "backup":
        if value in (None, "off"):
            sched.pop("backup_every", None)
        else:
            sched["backup_every"] = parse_every(value)
    elif kind == "restart":
        if value in (None, "off"):
            sched.pop("restart_at", None)
        else:
            sched["restart_at"] = parse_at(value)
    else:
        die("Schedule kind must be backup or restart.")
    s.update(schedules=sched)
    ok(f"'{s.name}' schedule: {', '.join(describe(sched)) or 'none'}")
    if sched and not agent_installed():
        warn("Schedules run from the background agent. Turn it on with: mc agent install")


# ---------- state ----------
def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}


def save_state(state):
    write_json_atomic(STATE_FILE, state)


def log(msg):
    """A line in logs/agent.log (rotated at 1 MB). Never raises: a full disk must not stop the agent."""
    append_log(LOG_FILE, f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n", LOG_MAX, 3)


def log_change(action, reason, server=None):
    """Record an intentional system change made by the background agent with the reason why it was changed.
    The agent is strictly non-destructive: it never deletes user worlds or files. All repairs place
    replaced files into backups/. Changes are recorded in logs/agent-changes.log and logs/agent.log."""
    target = f"'{server}'" if server else "system"
    msg = f"{target}: {action} (reason: {reason})"
    log(f"CHANGE: {msg}")
    append_log(CHANGES_LOG, f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n", LOG_MAX, 3)
    events.add(server, "agent_change", msg)


def notify(title, msg):
    log(f"{title}: {msg}")
    if setting("notifications", True):
        platform.notify(title, msg)


# ---------- one reconcile pass ----------
def tick(state, first=False, now=None):
    now = now or time.time()
    state["heartbeat"] = now
    current = all_servers()
    names = {s.name for s in current}
    for gone in [n for n in state.get("servers", {}) if n not in names]:
        state["servers"].pop(gone)                       # deleted or renamed: don't keep its history forever
    for key in [k for k in state.get("alerts", {}) if k.partition(":")[2] and k.partition(":")[2] not in names]:
        state["alerts"].pop(key)
    managed = {s.name for s in current if mcserve_skip(s, state.setdefault("servers", {}).setdefault(s.name, {}))}
    for s in current:
        st = state.setdefault("servers", {}).setdefault(s.name, {})
        if s.name in managed:                            # mcserve runs it: no restarts, keep-alive, idle stop or schedules from here
            continue
        if s.busy():                                     # a backup, restore, upgrade or a person's stop is running: next pass
            continue
        try:
            reconcile(s, st, first, now)
        except Fail as e:
            log(f"{s.name}: {e}")
        except Exception as e:  # never let one server kill the agent
            log(f"{s.name}: unexpected {type(e).__name__}: {e}")
    try:
        record_metrics(state, now)
    except Exception as e:
        log(f"metrics: unexpected {type(e).__name__}: {e}")
    try:
        healed = vpn.heal()
        if healed:
            log(f"vpn: {healed}")
            log_change(f"healed VPN: {healed}", "VPN container or forwarder was unhealthy or down", None)
    except Exception as e:
        log(f"vpn: unexpected {type(e).__name__}: {e}")
    for s in [x for x in current if x.name not in managed]:      # one server's trouble must not stop the others
        try:
            voice.maintain(s, log)                      # Simple Voice Chat: its address follows the internet address
        except Exception as e:
            log(f"voice {s.name}: unexpected {type(e).__name__}: {e}")
    for s in [x for x in current if x.name not in managed]:      # temporary bans that have run out
        try:
            for name in moderation.sweep(s):
                log(f"{s.name}: lifted the temporary ban of {name}")
                log_change(f"lifted temporary ban of {name}", "temporary ban duration expired", s.name)
        except Exception as e:
            log(f"bans {s.name}: unexpected {type(e).__name__}: {e}")
    try:
        if repair.auto_enabled() and now - state.get("autofix_at", 0) >= repair.AUTO_EVERY:
            state["autofix_at"] = now                   # `mc fix auto on`: the mods of stopped servers, never more often than this
            for name, line in repair.auto(current):
                log(f"auto fix: {name}: {line}")
                events.add(name, "info", f"auto fix: {line}")
                log_change(f"auto-repaired mod: {line}", "auto_fix is enabled and issues were found", name)
    except Exception as e:
        log(f"auto fix: unexpected {type(e).__name__}: {e}")
    try:
        changed = share.bonjour_ensure()            # local mode: keep the invite name published, re-publish if the IP changed
        if changed:
            log(f"share: {changed}")
            log_change(f"updated local share: {changed}", "local IP address changed or broadcast needed", None)
    except Exception as e:
        log(f"share: unexpected {type(e).__name__}: {e}")
    for s in current:                                   # Friends on my Wi-Fi: open only while the world runs (also under mcserve)
        try:
            said = relay.ensure(s)
            if said:
                log(f"{s.name}: {said}")
                log_change(said, "the switch is per world and follows the world, the whitelist and the Wi-Fi address", s.name)
        except Exception as e:
            log(f"wifi {s.name}: unexpected {type(e).__name__}: {e}")
    try:
        from . import menubar                           # imported here: menubar itself imports this module
        revived = menubar.supervise()                   # the icon died without saying goodbye while a server runs: show it again
        if revived:
            log(f"menubar: {revived}")
            events.add(None, "info", revived)
            log_change("revived menu bar icon", "menu bar process was not running while a server is up", None)
    except Exception as e:
        log(f"menubar: unexpected {type(e).__name__}: {e}")
    return state


def mcserve_skip(s, st):
    """True while mcserve runs this world (a live run marker, see Server.mcserve_run): the agent leaves it alone. Said once in the
    log when that starts and once when it ends, not on every pass. mc gives the world up: a `desired: running` left from mc's own
    last run becomes stopped, so the agent can't "crash-restart" the world after mcserve stops it."""
    try:
        live = s.mcserve_run() is not None
    except Exception as e:  # noqa: BLE001 - an unreadable marker must not stop the pass
        log(f"{s.name}: couldn't read the mcserve run marker: {type(e).__name__}: {e}")
        return False
    if live and not st.get("mcserve"):
        st["mcserve"] = True
        log(f"{s.name}: running under mcserve; the agent leaves it alone until mcserve stops it")
        try:
            if s.inst.desired == "running":
                s.update(desired="stopped")
        except Exception as e:  # noqa: BLE001
            log(f"{s.name}: couldn't hand the world over to mcserve: {type(e).__name__}: {e}")
    elif not live and st.pop("mcserve", None):
        log(f"{s.name}: no longer running under mcserve")
    return live


def reconcile(s, st, first, now):
    inst = s.inst
    if s.docker and not dk.available():
        return  # Docker is down or restarting: we can't tell what state the server is in, so change nothing
    if s.docker and dk.unanswered(s.container):
        return  # Docker is there, but said nothing about this server
    state = s.state()

    # 1. autostart at login
    if first and inst.autostart and state == "stopped":
        log(f"{s.name}: autostart")
        log_change("started server", "configured for autostart at login", s.name)
        servers.start(s)
        return

    # 2a. machine rebooted / power lost while it was running (no exit code recorded) -> bring it back
    if first and inst.keep_alive and inst.desired == "running" and state == "stopped" and s.last_exit() is None:
        log(f"{s.name}: was running before this machine restarted; starting again")
        log_change("started server", "server was running before reboot and keep_alive is enabled", s.name)
        servers.start(s)
        return

    # 2b. stopped from inside the game (/stop) -> respect it
    if inst.desired == "running" and state == "stopped":
        s.update(desired="stopped")
        return

    # 3. crash handling
    if state == "crashed":
        crashes = [t for t in st.get("crashes", []) if now - t < CRASH_WINDOW]
        if st.get("crash_seen") != s.started_at():
            st["crash_seen"] = s.started_at()
            crashes.append(now)
            headline = servers.crash_summary(s)["headline"]
            servers.record_crash(s, headline)
            notify(f"Minecraft '{s.name}' crashed", headline)
        st["crashes"] = crashes
        if inst.keep_alive:
            if s.loader_info.content:
                from . import moddoctor, repair
                probs = moddoctor.problems(moddoctor.check(s))
                if probs and repair.auto_enabled():
                    try:
                        for line in repair.repair_mods(s):
                            log_change("auto-repaired mods after crash", line, s.name)
                    except Fail:
                        pass
                    probs = moddoctor.problems(moddoctor.check(s))
                if probs:
                    if not st.get("gave_up"):
                        st["gave_up"] = True
                        notify(f"'{s.name}' has a mod problem", f"Not restarting until fixed: {probs[0].message}")
                        log_change("paused crash restarts", f"blocking mod problem: {probs[0].message}", s.name)
                    return
            if len(crashes) > MAX_CRASHES:
                if not st.get("gave_up"):
                    st["gave_up"] = True
                    notify(f"'{s.name}' keeps crashing", f"Not restarting again. See: mc -s {s.name} crash")
                    log_change("paused crash restarts", f"exceeded maximum crashes ({MAX_CRASHES}) within {CRASH_WINDOW // 60} minutes", s.name)
                return
            if s.inst.desired != "running":      # checking and repairing the mods takes a while: `mc stop` since then wins
                return
            log(f"{s.name}: keep-alive restart (crash {len(crashes)})")
            log_change("restarted server", f"server crashed (crash #{len(crashes)}) and keep_alive is enabled", s.name)
            try:
                servers.start(s)
            except Fail as e:
                log(f"{s.name}: keep-alive restart failed: {e}")
                if not getattr(e, "recorded", False):
                    events.add(s.name, "alert", f"restart failed: {e}")
        return
    if state == "running":
        st.pop("gave_up", None)
        started = s.started_at()
        if started and now - started >= 30:
            from . import mods
            mods.mark_good(s)
            if st.get("up_noted") != started:
                st["up_noted"] = started
                servers.note_up(s, events.run_id(s.name, started))

    # 4. schedules (only while running)
    if state != "running":
        return
    sched = inst.schedules
    every = sched.get("backup_every")
    if every and now - st.get("last_backup", 0) >= every and now >= st.get("backup_retry_at", 0):
        scheduled_backup(s, st, now)
    at = sched.get("restart_at")
    if at:
        today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        hh, mm = map(int, at.split(":"))
        due = datetime.fromtimestamp(now).replace(hour=hh, minute=mm, second=0)
        if st.get("last_restart_day") != today and due.timestamp() <= now < due.timestamp() + 15 * 60:
            st["last_restart_day"] = today
            log(f"{s.name}: scheduled restart (60 s countdown)")
            log_change("initiated scheduled restart countdown", f"scheduled daily restart time ({at}) reached", s.name)
            countdown.schedule(s, "restart", 60)      # its own process: warns the players without stalling the agent

    # 5. join notifications
    watch_joins(s, st)

    # 6. nobody on for `idle_stop` minutes -> stop it (an unattended Mac shouldn't run its battery flat for an empty world)
    said = idle.check(s, st, now)
    if said:
        log_change("stopping idle server", f"{said} (0 players online)", s.name)
        notify(f"'{s.name}' is stopping", f"{said.capitalize()}. Cancel: mc -s {s.name} cancel")


def scheduled_backup(s, st, now):
    """One scheduled backup. A failure is told once and retried after BACKUP_RETRY: not on every 30-second pass, which would
    hammer a full disk and repeat the alert; whatever else the server is owed goes on in the meantime."""
    inst = s.inst
    try:
        made = backups.make_backup(s)
    except Busy:                                    # something else holds the server for a moment: look again soon, say nothing
        st["backup_retry_at"] = now + 120
        return
    except Exception as e:                          # Fail (disk full...) or anything unexpected
        st["backup_retry_at"] = now + BACKUP_RETRY
        log(f"{s.name}: scheduled backup failed: {type(e).__name__}: {e}")
        if not st.get("backup_failed"):
            st["backup_failed"] = True
            alerts.deliver("alert", s.name, f"The scheduled backup of '{s.name}' failed: {e}. "
                           f"Trying again in {BACKUP_RETRY // 60} minutes.", log, record=not getattr(e, "recorded", False))
        return
    st["last_backup"] = now                         # recorded at once: a failing prune or copy below must not repeat the backup
    st.pop("backup_retry_at", None)
    st.pop("backup_failed", None)
    log(f"{s.name}: scheduled backup")
    log_change("created scheduled backup", f"backup schedule interval ({inst.schedules.get('backup_every')}s) elapsed", s.name)
    if backups.status(made) != "verified":
        alerts.deliver("alert", s.name, f"The scheduled backup of '{s.name}' failed verification ({made.name}).", log,
                       record=False)                  # the check itself wrote it down
    try:
        backups.prune(s, inst.backup_keep, quiet=True)
    except Exception as e:
        log(f"{s.name}: pruning old backups failed: {type(e).__name__}: {e}")
    if inst.backup_push_to:
        try:
            backups.push(s)
        except Exception as e:
            alerts.deliver("alert", s.name, f"Couldn't copy the backup of '{s.name}' to {inst.backup_push_to}: {e}", log)


MAX_JOIN_READ = 4 * 1024 * 1024          # most of a log read in one pass (a busy server writes far less in 30 s)


def watch_joins(s, st):
    """Log joins/leaves as events (always) and send a notification for joins when `notify_joins` is on.

    Only a line the server wrote itself counts (game.JOIN_LEAVE_RE is anchored: chat cannot fake a join), only whole lines are
    read (a half-written one waits for the next pass), and a new latest.log (a different file, even a bigger one) is read from
    its start."""
    try:
        stat = s.log_path.stat()
    except OSError:
        return
    size, ino = stat.st_size, stat.st_ino
    pos = st.get("log_pos", size)
    if st.get("log_ino", ino) != ino or size < pos:
        pos = 0
    st["log_ino"] = ino
    if size > pos:
        try:
            with open(s.log_path, "rb") as f:
                f.seek(pos)
                data = f.read(MAX_JOIN_READ)
        except OSError:
            return
        end = data.rfind(b"\n") + 1
        if end == 0 and len(data) < MAX_JOIN_READ:
            return                                  # no complete line yet
        chunk = data[:end] if end else data
        for line in chunk.decode(errors="replace").splitlines():
            m = game.JOIN_LEAVE_RE.match(line)
            if not m:
                continue
            who, what = m.group(2), m.group(3)
            events.add(s.name, "join" if what == "joined" else "leave", f"{who} {what}")
            if what == "joined" and setting("notify_joins", False):
                notify(f"{who} joined '{s.name}'", "Minecraft")
            alerts.send_webhook(f"{who} {what} '{s.name}'", joins=True)
            if what == "joined":
                try:
                    if moderation.enforce(s, who, say=lambda level, server, text: alerts.deliver(level, server, text, log)):
                        log(f"{s.name}: banned {who} (blocklist)")
                except Exception as e:                      # noqa: BLE001 - the join feed must go on
                    log(f"{s.name}: blocklist check failed: {type(e).__name__}: {e}")
        pos += len(chunk)
    st["log_pos"] = pos


_sampler = None


def record_metrics(state, now):
    """Append one resource sample (Mac + every server) for the dashboard's 1 h / 24 h graphs; prune once a day."""
    global _sampler
    from .resources import Sampler
    if _sampler is None:
        _sampler = Sampler()
        return                      # the first sample after a (re)start has no CPU baseline yet
    row = metrics.row(_sampler, all_servers(), now)
    metrics.append(row)
    if now - state.get("metrics_pruned", 0) > 86400:
        metrics.prune(now)
        state["metrics_pruned"] = now
    if alerts.enabled():
        for level, server, text in alerts.check(state, row, all_servers(), now) + alerts.check_vpn(state, now):
            alerts.deliver(level, server, text, log)


# ---------- loop ----------
def code_stamp():
    """Changes whenever mcctl's source does, so a long-running agent (or the menu bar icon) can notice it's out of date.
    A file an editor is replacing right now (listed, then gone when looked at) is skipped: it counts at the next look."""
    newest = 0
    for p in Path(__file__).parent.glob("*.py"):
        if p.name.startswith("."):                      # an editor's lock or swap file is not source
            continue
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            continue
    return newest


def next_delay():
    """Seconds until the next pass: the normal tick while anything is running or wanted running (crash restarts,
    scheduled backups, alerts, the VPN), a slower one when the whole system is idle."""
    try:
        if setting("vpn_desired"):
            return TICK
        names = set() if platform.IS_WIN else session_names()
        for s in all_servers():
            if s.up(names if not platform.IS_WIN else None) or s.inst.desired == "running":
                return TICK
    except Exception:
        return TICK
    return IDLE_TICK


def boot_time():
    try:
        return psutil.boot_time()
    except Exception:
        return None


def fresh_boot(state, boot):
    """Is this agent the first one since the machine started? Only then are autostart and the 'it was running before the power
    went' rescue wanted. A restart for any other reason (mc agent install, a kickstart, a crash, new code) is not a login: it
    must not start a server somebody stopped. A state file without a boot time (first run, or written by an older mc) is not
    a boot: it can't be told, and starting servers on a guess is the worse mistake."""
    prev = state.get("boot")
    return prev is not None and boot is not None and abs(prev - boot) > 60


def hold_since():
    """When `mc agent hold on` was turned on (seconds since the epoch), or None when the agent follows code changes."""
    v = setting("agent_hold")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def hold_hours(now=None):
    since = hold_since()
    return None if since is None else ((now or time.time()) - since) / 3600


def set_hold(on):
    """Development switch. While it is on the agent keeps running when mcctl's source changes, instead of exiting to be restarted
    on the new code (that restart used to happen on every save). `mc agent reload` applies the changes when you are done."""
    save_setting("agent_hold", time.time() if on else None)
    if on:
        ok("Agent hold on: it keeps running when the code changes. When you are done: mc agent reload   (then mc agent hold off)")
    else:
        ok("Agent hold off: it restarts on new code by itself again.")


def reload():
    """Restart the installed agent now, so it runs the current code."""
    if not agent_installed():
        die("The agent isn't installed. Turn it on with: mc agent install")
    if platform.IS_MAC:
        r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{_launchd_label()}"], capture_output=True, text=True)
    elif platform.IS_WIN:
        _schtasks("/End", "/TN", WIN_TASK_NAME)          # fails when the task isn't running, which is fine: /Run says what matters
        r = _schtasks("/Run", "/TN", WIN_TASK_NAME)
    else:
        r = _systemctl("restart", UNIT_NAME)
    if r.returncode != 0:
        die(f"Couldn't restart the agent: {(r.stderr or r.stdout).strip() or 'exit code ' + str(r.returncode)}")
    ok("Agent restarted on the current code.")
    if hold_since() is not None:
        info("  The hold is still on; turn it off when you are done: mc agent hold off")


def _on_term(signum, frame):
    sys.exit(0)             # SystemExit in the main thread: `finally` blocks run (a backup in progress turns saving back on)


class PassTimeout(BaseException):
    """The watchdog gave up on a pass. A BaseException on purpose: the per-server `except Exception` handlers inside the pass
    must not swallow it (the alarm fires once, so a swallowed one would leave the rest of the pass unguarded)."""


def _on_alarm(signum, frame):
    raise PassTimeout(f"one pass took longer than {PASS_TIMEOUT // 60} minutes")


def run_forever():
    """Entry point for launchd / Task Scheduler. Holds a lock so only one agent runs."""
    lock = open(ROOT / ".mc-agent.lock", "w+", encoding="utf-8")
    try:
        platform.lock_fd(lock.fileno(), blocking=False)
    except (BlockingIOError, PermissionError, OSError):
        lock.close()
        print("mc agent is already running.", file=sys.stderr)
        sys.exit(0)
    try:
        _loop()
    finally:
        with contextlib.suppress(OSError):
            platform.unlock_fd(lock.fileno())
        lock.close()


def _watchdog(seconds):
    """Arm (seconds) or disarm (0) the pass watchdog. Windows has no alarm signal, so a hung pass is not abandoned there."""
    if hasattr(signal, "SIGALRM"):
        signal.alarm(seconds)


def _loop():
    log("agent started")
    signal.signal(signal.SIGTERM, _on_term)
    if hasattr(signal, "SIGALRM"):
        signal.signal(signal.SIGALRM, _on_alarm)
    boot = boot_time()
    first = fresh_boot(load_state(), boot)
    stamp = code_stamp()
    held_told = False
    while True:
        try:
            _watchdog(PASS_TIMEOUT)                      # a pass stuck in a hung docker/ssh/network call is abandoned, not waited on
            state = tick(load_state(), first=first)
            state.pop("reloaded", None)
            if boot is not None:
                state["boot"] = boot
            first = False
            if code_stamp() != stamp:
                if hold_since() is None:
                    # An agent running old code can misread servers it doesn't know about (it once marked a Docker
                    # server as stopped). Exit cleanly; launchd/systemd/mc_agent restart us on the new code.
                    log("mcctl code changed; restarting the agent")
                    state["reloaded"] = True             # mc_agent.py (Windows) starts us again only when it finds this
                    save_state(state)
                    sys.exit(0)
                if not held_told:
                    held_told = True
                    log("code changed; restart held (mc agent reload when done)")
            else:
                held_told = False
            save_state(state)
        except (Exception, PassTimeout) as e:            # the loop never dies: log it and look again next time
            log(f"pass failed: {type(e).__name__}: {e}")
        finally:
            _watchdog(0)
        time.sleep(next_delay())


# ---------- install as a login service ----------
def legacy_plists():
    """(label, plist path) of every earlier launchd name this agent may still be installed under."""
    return [(label, LAUNCH_DIR / f"{label}.plist") for label in LEGACY_LABELS]


def legacy_installed():
    """True while the agent is installed only under an earlier launchd name (mc agent install moves it)."""
    return platform.IS_MAC and not PLIST.exists() and any(plist.exists() for _, plist in legacy_plists())


def _launchd_label():
    """The label the agent is loaded under: the current one, or an earlier one until it is moved."""
    if PLIST.exists():
        return LABEL
    return next((label for label, plist in legacy_plists() if plist.exists()), LABEL)


def _remove_legacy():
    """Boot out and delete an agent installed under an earlier label. True if there was one."""
    found = False
    for label, plist in legacy_plists():
        loaded = subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True).returncode == 0
        found = found or loaded or plist.exists()
        plist.unlink(missing_ok=True)
    return found


WIN_TASK_NAME = "mc-server-manager-agent"

_WIN_SETTINGS_ORDER = (
    "MultipleInstancesPolicy",
    "DisallowStartIfOnBatteries",
    "StopIfGoingOnBatteries",
    "AllowHardTerminate",
    "StartWhenAvailable",
    "RunOnlyIfNetworkAvailable",
    "IdleSettings",
    "NetworkSettings",
    "AllowStartOnDemand",
    "Enabled",
    "Hidden",
    "RunOnlyIfIdle",
    "DisallowStartOnRemoteAppSession",
    "UseUnifiedSchedulingEngine",
    "WakeToRun",
    "ExecutionTimeLimit",
    "DeleteExpiredTaskAfter",
    "Priority",
    "RestartOnFailure",
)


def _decode_schtasks_output(raw):
    if not isinstance(raw, bytes):
        return raw
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw:
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _schtasks(*args):
    r = subprocess.run(["schtasks", *args], capture_output=True)
    if isinstance(r.stdout, bytes) or isinstance(r.stderr, bytes):
        return subprocess.CompletedProcess(
            r.args,
            r.returncode,
            _decode_schtasks_output(r.stdout),
            _decode_schtasks_output(r.stderr),
        )
    return r


def _relax_windows_task_xml(xml_text: str) -> str:
    """Remove Task Scheduler's 72 h stop limit and battery restrictions while keeping XSD element order."""
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    ns = root.tag.split("}")[0].strip("{") if "}" in root.tag else ""
    if ns:
        ET.register_namespace("", ns)

    def qname(name: str) -> str:
        return f"{{{ns}}}{name}" if ns else name

    def local(elem: ET.Element) -> str:
        return elem.tag.split("}", 1)[1] if "}" in elem.tag else elem.tag

    settings = root.find(qname("Settings"))
    if settings is None:
        settings = ET.SubElement(root, qname("Settings"))

    rank = {name: i for i, name in enumerate(_WIN_SETTINGS_ORDER)}
    for name, value in (
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("ExecutionTimeLimit", "PT0S"),
    ):
        elem = settings.find(qname(name))
        if elem is None:
            elem = ET.Element(qname(name))
            target_rank = rank[name]
            insert_at = len(settings)
            for idx, child in enumerate(settings):
                if rank.get(local(child), len(_WIN_SETTINGS_ORDER)) > target_rank:
                    insert_at = idx
                    break
            settings.insert(insert_at, elem)
        elem.text = value

    return '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(root, encoding="unicode")


def agent_installed():
    if platform.IS_MAC:
        return PLIST.exists() or any(plist.exists() for _, plist in legacy_plists())
    if platform.IS_WIN:
        return _schtasks("/Query", "/TN", WIN_TASK_NAME).returncode == 0
    return UNIT.exists()


def _systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def agent_running():
    if platform.IS_MAC:
        r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{_launchd_label()}"], capture_output=True, text=True)
        return r.returncode == 0 and "state = running" in r.stdout
    if platform.IS_WIN:
        r = _schtasks("/Query", "/TN", WIN_TASK_NAME, "/FO", "LIST")
        return r.returncode == 0 and "Running" in r.stdout
    return _systemctl("is-active", UNIT_NAME).stdout.strip() == "active"


def heartbeat_age():
    hb = load_state().get("heartbeat")
    return None if hb is None else time.time() - hb


def launchd_last_exit():
    """Exit code launchd last saw for the agent job, or None if unknown."""
    if not platform.IS_MAC:
        return None
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{_launchd_label()}"], capture_output=True, text=True)
    m = re.search(r"last exit code = (-?\d+)", r.stdout)
    return int(m.group(1)) if m else None


def python_bin():
    if platform.IS_WIN:
        win_py = ROOT / ".venv" / "Scripts" / "python.exe"
        return str(win_py if win_py.exists() else Path(sys.executable))
    py = ROOT / ".venv" / "bin" / "python3.14"
    return str(py if py.exists() else ROOT / ".venv" / "bin" / "python")


def unit_text():
    path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    return (
        "[Unit]\nDescription=mc server manager agent\nAfter=network-online.target\n\n"
        "[Service]\n"
        f"ExecStart={python_bin()} -m mcctl agent run\n"
        f"WorkingDirectory={ROOT}\n"
        f"Environment=PYTHONPATH={ROOT}\nEnvironment=PATH={path}\n"
        f"StandardOutput=append:{LOG_FILE}\nStandardError=append:{LOG_FILE}\n"
        # servers live in tmux sessions the agent started: restarting the agent must leave them (and their Java) running, which
        # the default KillMode (kill the whole control group) would not
        "KillMode=process\nRestart=always\nRestartSec=30\n\n[Install]\nWantedBy=default.target\n"
    )


def install_systemd():
    if not shutil.which("systemctl"):
        die("systemctl not found; run `mc agent run` under your own supervisor.")
    LOG_FILE.parent.mkdir(exist_ok=True)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(UNIT, unit_text())
    _systemctl("daemon-reload")
    r = _systemctl("enable", "--now", UNIT_NAME)
    if r.returncode != 0:
        die(f"systemctl refused to start the agent: {r.stderr.strip()}")
    ok("Background agent installed as a systemd user service (checks every 30 seconds).")
    info("  To keep it running after you log out (VPS): sudo loginctl enable-linger $USER")
    info("  Turn things on per server: mc set autostart on | mc set keep_alive on | mc schedule backup 6h")


def _register_windows_task_xml(xml_text):
    """Create the agent task, or replace it, from a task definition. Returns what schtasks said."""
    xml_path = LOG_FILE.parent / ".mc-agent-task.xml"
    try:
        xml_path.write_bytes(xml_text.encode("utf-16"))
        return _schtasks("/Create", "/F", "/TN", WIN_TASK_NAME, "/XML", str(xml_path))
    finally:
        xml_path.unlink(missing_ok=True)


def _one_users_task_xml(account, program, arguments):
    """The agent task for `schtasks /XML`, started when `account` logs on and no one else. `schtasks /SC ONLOGON` means "when any
    user logs on", which Windows lets only an administrator register; one user's own logon is open to that user."""
    ns = "http://schemas.microsoft.com/windows/2004/02/mit/task"

    def add(parent, name, text=None):
        element = ET.SubElement(parent, f"{{{ns}}}{name}")
        element.text = text
        return element

    ET.register_namespace("", ns)
    task = ET.Element(f"{{{ns}}}Task", version="1.4")
    trigger = add(add(task, "Triggers"), "LogonTrigger")
    add(trigger, "Enabled", "true")
    add(trigger, "UserId", account)
    principal = add(add(task, "Principals"), "Principal")
    principal.set("id", "Author")
    add(principal, "UserId", account)
    add(principal, "LogonType", "InteractiveToken")
    add(principal, "RunLevel", "LeastPrivilege")
    add(task, "Settings")                          # _relax_windows_task_xml fills it
    actions = add(task, "Actions")
    actions.set("Context", "Author")
    command = add(actions, "Exec")
    add(command, "Command", program)
    add(command, "Arguments", arguments)
    add(command, "WorkingDirectory", str(ROOT))
    return _relax_windows_task_xml(ET.tostring(task, encoding="unicode"))


def install_windows_task():
    LOG_FILE.parent.mkdir(exist_ok=True)
    # Task Scheduler gives a program none of what mc.cmd sets, and schtasks can't set it: mc_agent.py does, then runs the agent
    program, arguments = python_bin(), f'"{ROOT / "mc_agent.py"}"'
    r = _schtasks("/Create", "/F", "/SC", "ONLOGON", "/TN", WIN_TASK_NAME, "/TR", f'"{program}" {arguments}')
    if r.returncode == 0:
        q = _schtasks("/Query", "/TN", WIN_TASK_NAME, "/XML")
        if q.returncode == 0 and isinstance(q.stdout, str) and "<Task" in q.stdout:
            r2 = _register_windows_task_xml(_relax_windows_task_xml(q.stdout))
            if r2.returncode != 0:
                die(f"schtasks refused to update agent task settings: {(r2.stderr or r2.stdout).strip()}")
    else:
        refused = (r.stderr or r.stdout).strip()
        account = platform.windows_account()
        r = _register_windows_task_xml(_one_users_task_xml(account, program, arguments)) if account else None
        if r is None or r.returncode != 0:
            why = f" ({(r.stderr or r.stdout).strip()})" if r is not None else ""
            die(f"schtasks refused to register the agent: {refused}{why}")
        info("  Registered for your account only: a task for every user's logon needs administrator rights.")
    _schtasks("/Run", "/TN", WIN_TASK_NAME)
    ok("Background agent installed as a Windows Task Scheduler job (runs at logon).")
    info("  Turn things on per server: mc set autostart on | mc set keep_alive on | mc schedule backup 6h")


def install():
    if platform.IS_WIN:
        return install_windows_task()
    if not platform.IS_MAC:
        return install_systemd()
    LOG_FILE.parent.mkdir(exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LABEL,
        # Invoke the venv's python directly (not the `mc` shell script): launchd-spawned
        # processes don't inherit Terminal's TCC grant for ~/Documents, so the `/bin/sh` +
        # `cd`/`realpath` dance in `mc` fails with "Operation not permitted" before Python even
        # starts. One binary here means one thing to grant Full Disk Access to (see `mc agent`).
        "ProgramArguments": [python_bin(), "-m", "mcctl", "agent", "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "WorkingDirectory": str(ROOT),
        "StandardOutPath": str(LOG_FILE),
        "StandardErrorPath": str(LOG_FILE),
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONPATH": str(ROOT),
        },
    }
    if PLIST.exists():
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    for label, _ in legacy_plists():          # stop an agent installed under an earlier name before the new one starts
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
    write_atomic(PLIST, plistlib.dumps(plist))
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], capture_output=True, text=True)
    if r.returncode != 0:
        die(f"launchctl refused to load the agent: {r.stderr.strip()}")
    if _remove_legacy():
        info("  Moved the agent from its earlier name to " + LABEL + ".")
    ok("Background agent installed: it starts at login and checks your servers every 30 seconds.")
    info("  Turn things on per server: mc set autostart on | mc set keep_alive on | mc schedule backup 6h")


def uninstall():
    if platform.IS_MAC:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        PLIST.unlink(missing_ok=True)
        _remove_legacy()
    elif platform.IS_WIN:
        _schtasks("/End", "/TN", WIN_TASK_NAME)
        _schtasks("/Delete", "/F", "/TN", WIN_TASK_NAME)
    else:
        _systemctl("disable", "--now", UNIT_NAME)
        UNIT.unlink(missing_ok=True)
        _systemctl("daemon-reload")
    ok("Background agent removed. Servers keep running; nothing restarts them automatically now.")
