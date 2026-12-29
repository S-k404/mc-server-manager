"""The menu bar icon (macOS): what it collects, what its buttons do, and when it lives. `menubar_mac.py` draws it.

`servers.start` and `vpn.start` call `ensure_running()`, so the icon appears when either starts. By default it then stays (the
setting menubar_stay), so a world can be started from it; with that switched off it leaves about 20 seconds after the last server
stopped and the VPN is off. Quit in its menu always takes it away. `mc menubar --stay` keeps it up regardless.
Everything it shows is read through the same service functions as the CLI and the dashboard (Sampler, Server.state,
network.display_address, vpn.status, ...), and every button calls the function the matching command calls.
"""
import importlib.util
import json
import os
import random
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import psutil

from . import agent, backups, cat, core, countdown, errlog, metrics, network, platform, servers, settings_schema, share, vpn
from . import menupages as pg
from . import container as dk
from .atomic import write_json_atomic
from .core import ROOT, Fail, all_servers, die, get_server, info, ok, save_setting, setting
from .menupages import DEFAULT_PREFS, PORTAL_DEFAULT, Row, Snapshot, fmt_age, plural
from .resources import Sampler

LOCK = ROOT / ".mc-menubar.lock"
STATE = ROOT / ".mc-menubar.json"
LOG = ROOT / "logs" / "menubar.log"
LOG_MAX = 512 * 1024   # a new icon starts a fresh log once the old one is bigger than this (the old one is kept as menubar.log.1)
POLL_OPEN = 3          # seconds between samples while the popover is open
POLL_BUSY = 1          # ... and while it is open and something is starting or stopping
POLL_CLOSED = 15       # ... and while it is closed (the player count next to the icon stays fresh)
POLL_SLOW = 30         # Docker, the VPN and the agent are asked this often; the answer is reused in between
LINGER = 20            # the icon leaves this long after the last server stopped
FIRST_GRACE = 45       # ... but never sooner than this after it appeared
STARTUP_CHECKS = 15    # `mc menubar` waits this many 0.2 s steps, then checks that the icon is still running
BEAT_STALE = 45        # a state file that says "running" with no icon behind it and no heartbeat for this long: the icon died
REVIVE_MAX = 3         # the agent brings a dead icon back at most this many times ...
REVIVE_WINDOW = 15 * 60  # ... within this many seconds
IMPORT_CHECK = 30      # seconds a "does the new code import?" check may take
FRESH_ENV = "MC_MENUBAR_FRESH"      # set for an icon that was started afresh because it sat behind the notch: it does not do it again
PORTAL_WAIT = 0.7      # seconds mc serv's page on this Mac gets to answer
LOOPBACK = ("localhost", "127.0.0.1", "::1")
LEAVING = False        # this process is on its way out on purpose (see mark_exit)


def available():
    """PyObjC is installed (./install.sh adds it on a Mac)."""
    return importlib.util.find_spec("AppKit") is not None


def count_enabled():
    return bool(setting("menubar_count", True))


def prefs():
    """The settings the Settings page switches, as they are now."""
    return {key: bool(setting(key, default)) for key, default in DEFAULT_PREFS.items()}


def toggle_pref(key):
    """Flip one of them and return the new value. `menubar` off only keeps the icon from appearing next time (`mc menubar off`
    also takes it away now)."""
    if key not in DEFAULT_PREFS:
        raise Fail(f"'{key}' is not a menu bar setting.")
    new = not bool(setting(key, DEFAULT_PREFS[key]))
    save_setting(key, new)
    return new


# ---------- mc serv, the web portal beside this app ----------
def clean_portal(text):
    """"http://localhost:8080" from what a person typed, or None. Only an address on this Mac, with nothing after the port: it is
    opened in the browser and asked over the loopback."""
    text = str(text or "").strip()
    if not text or len(text) > 100 or any(ch <= " " or ord(ch) > 126 for ch in text):
        return None
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in LOOPBACK or parts.username or parts.password:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment or port == 0:
        return None
    where = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{where}" + (f":{port}" if port else "")


def portal_address():
    """The address of mc serv as set, else the usual one."""
    return clean_portal(setting("mcserve_url")) or PORTAL_DEFAULT


def set_portal_address(text):
    url = clean_portal(text)
    if url is None:
        raise Fail("Use an address on this Mac, like localhost:8080.")
    save_setting("mcserve_url", url)
    return url


def portal_answers(url):
    """Whether mc serv's page answers on 127.0.0.1. A plain short look, not core.http: that one retries, goes through a proxy and
    reports the failure, and "not running" is the ordinary answer here."""
    parts = urllib.parse.urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        if parts.scheme == "https":                              # its own certificate is for its name, not for 127.0.0.1
            socket.create_connection(("127.0.0.1", port), timeout=PORTAL_WAIT).close()
            return True
        fetch = urllib.request.build_opener(urllib.request.ProxyHandler({})).open       # no proxy: this Mac only
        with fetch(f"http://127.0.0.1:{port}/api/healthz", timeout=PORTAL_WAIT) as reply:
            data = json.loads(reply.read(1000))
        return isinstance(data, dict) and data.get("status") == "ok"
    except Exception:                                            # noqa: BLE001 - whatever is there, it is not mc serv answering
        return False


# ---------- collecting ----------
def addresses(s):
    """[(label, text)] for a server, from network.display_address only: hidden mode must stay hidden here too."""
    a = network.display_address(s)
    out = [("This Mac", a["this_mac"])]
    if a["wifi"]:
        out.append(("Local name" if a["mode"] == "local" else "Wi-Fi", a["wifi"]))
    if a["internet"]:
        out.append(("Internet", a["internet"]))
    return out


def net_quick():
    """What can be said without asking Docker."""
    on = vpn.enabled()
    mac_vpn = platform.vpn_active()
    return {"vpn_on": on, "share_mode": share.mode(), "docker": None, "tunnel": "checking" if on else None, "mac_vpn": mac_vpn,
            "proton_lan": None, "forward_server": vpn.forward_server() if on else None}


def net_info():
    """The Network page's facts. Slow (Docker answers in seconds on a Mac): the Collector runs it on a side thread."""
    n = net_quick()
    if n["mac_vpn"]:
        n["proton_lan"] = platform.proton_allows_lan()
    n["docker"] = dk.available()
    if not n["vpn_on"]:
        n["tunnel"] = None
        return n
    if not n["docker"]:
        n["tunnel"] = "down"
        return n
    st = vpn.status()
    containers = st.get("containers", {})
    n["forward_state"] = containers.get(vpn.FORWARD)
    n["port"] = st.get("port")
    n["proxy_up"] = st.get("proxy_up")
    if containers.get(vpn.VPN) != "running":
        n["tunnel"] = "down"
    else:
        n["tunnel"] = "ok" if st.get("vpn_health") == "healthy" and n["port"] else "connecting"
    where = re.sub(r"\s*\(.*\)$", "", st.get("exit") or "")        # "Amsterdam, NL (1.2.3.4)" -> "Amsterdam, NL"; a bare address is no place
    n["exit"] = None if re.fullmatch(r"[\d.]*", where) else where
    lag = vpn.last_latency(st.get("public")) if st.get("public") else None
    n["latency"] = lag["ms"] if lag else None
    return n


def server_settings(s):
    """The values the Server settings page edits, as strings, for the settings this server's version really has."""
    props, inst = s.props(), s.inst
    out = {}
    for key in sorted(pg.EDITABLE_KEYS | set(pg.READ_ONLY)):
        setting = settings_schema.BY_KEY.get(key)
        if setting is None:
            continue
        if setting in settings_schema.INSTANCE:
            value = getattr(inst, setting.key, None)
            if value is not None:
                out[key] = str(value).lower() if isinstance(value, bool) else str(value)
        elif setting.key in props:
            out[key] = props[setting.key]
    return out


def history(seconds=3600, points=30):
    """The last hour for the little charts: the Mac's CPU and memory, and each server's players and tick time. Reads only the end
    of the metrics file, once."""
    rows = metrics.tail(seconds)
    out = {"cpu": metrics.series("sys", "cpu", seconds, points=points, rows=rows),
           "ram": metrics.series("sys", "ram", seconds, points=points, rows=rows), "servers": {}}
    for s in all_servers():
        out["servers"][s.name] = {key: metrics.series("server", key, seconds, server=s.name, points=points, rows=rows)
                                  for key in ("players", "mspt")}
    return out


def agent_state():
    try:
        if not agent.agent_installed():
            return "missing"
        return "ok" if agent.agent_running() else "down"
    except Exception:                                    # noqa: BLE001 - a status line is never worth an error
        return None


class Collector:
    """Takes snapshots. The servers are read every time (cheap: one tmux call, one console query each); Docker, the VPN and the
    agent on a side thread every POLL_SLOW seconds, so a slow `docker` never holds the popover up."""

    def __init__(self, sampler=None):
        self.sampler = sampler or Sampler(background_world=True)
        self._slow = (net_quick(), None, bool(setting("vpn_desired")), {})
        self._slow_at = None
        self._slow_busy = False
        self._portal = ""                                # mc serv's address while its page answers
        self._said = set()                               # read failures already logged (once each, not every 15 seconds)

    def _refresh_slow(self):
        try:
            url = portal_address()
            self._portal = url if portal_answers(url) else ""     # first: it is quick, Docker may not be
            self._slow = (net_info(), agent_state(), bool(setting("vpn_desired")), history())
        except Exception:                                # noqa: BLE001 - keep the last answer
            pass
        finally:
            self._slow_busy = False

    def refresh_soon(self):
        """The next snapshot asks again for what is otherwise asked every POLL_SLOW seconds (the popover just opened)."""
        self._slow_at = None

    def _maybe_slow(self, now, force):
        if self._slow_busy or not (force or self._slow_at is None or now - self._slow_at >= POLL_SLOW):
            return
        self._slow_busy, self._slow_at = True, now
        threading.Thread(target=self._refresh_slow, daemon=True, name="menubar-net").start()

    def row(self, s, names):
        st = self.sampler.server(s, with_game=True, sessions=names)
        plan = countdown.pending(s)
        listed = backups.list_backups(s)
        whitelist = s.prop("white-list") == "true"
        return Row(
            name=s.name, state=st.state, label=s.label, port=s.port, mcserve=bool(st.managed_by),
            players=list(st.players),
            ops=[e.get("name", "") for e in s.json_list("ops.json")] if st.players else [],
            max_players=st.max_players, tps=st.tps, mspt=st.mspt, cpu=st.cpu_percent, ram_gb=st.ram_gb, ram_max_gb=st.ram_max_gb,
            uptime_s=st.uptime_s, busy=s.busy(), countdown=plan["action"] if plan else None,
            countdown_left=plan["at"] - time.time() if plan else None,
            last_backup=time.time() - listed[0].stat().st_mtime if listed else None, backups=len(listed),
            whitelist=f"on, {plural(len(s.json_list('whitelist.json')), 'player')}" if whitelist else "off", addresses=addresses(s),
            ops_count=len(s.json_list("ops.json")), banned_count=len(s.json_list("banned-players.json")),
            settings=server_settings(s))

    def bare_row(self, s, names, error):
        """What can still be said about a server whose full row failed: its name and whether it is up. Dropping it instead would make a
        running server vanish from the popover, and the icon leave because nothing seemed to be running. Said once in the log."""
        key = (s.name, type(error).__name__, str(error)[:100])
        if key not in self._said and len(self._said) < 50:
            self._said.add(key)
            print(f"menubar problem: reading {s.name} failed: {type(error).__name__}: {error}", flush=True)
            errlog.record(error, ["menubar", "read", s.name])
        try:
            return Row(name=s.name, state=s.state(names), label=s.label, port=s.port, mcserve=s.owner(names) == "mcserve")
        except Exception:                                # noqa: BLE001 - not even that: skip it like a server that vanished
            return None

    def snapshot(self, now=None, force_slow=False):
        now = time.monotonic() if now is None else now
        self._maybe_slow(now, force_slow)
        names = core.session_names()
        rows = []
        for s in all_servers():
            try:
                rows.append(self.row(s, names))
            except (OSError, Fail, ValueError):          # its folder was renamed or deleted while we looked
                continue
            except Exception as e:                       # noqa: BLE001 - a bug while reading ONE server must not hide it
                bare = self.bare_row(s, names, e)
                if bare is not None:
                    rows.append(bare)
        try:
            system = self.sampler.system()
        except Exception:                                # noqa: BLE001
            system = None
        net, agent_, wanted, hist = self._slow
        return Snapshot(rows, net, system, agent_, wanted, time.time(), prefs(), hist, portal=self._portal,
                        portal_address=portal_address())


# ---------- buttons ----------
class Quiet(core.Reporter):
    """Collects what the service functions say (per thread) instead of printing it: the last line becomes the notification."""

    def __init__(self):
        self._local = threading.local()

    def lines(self):
        return self._local.__dict__.setdefault("lines", [])

    def ok(self, msg):
        self.lines().append(msg)

    def warn(self, msg):
        self.lines().append(msg)

    def info(self, msg): pass
    def heading(self, msg): pass
    def progress(self, msg): pass

    def take(self):
        out = list(self.lines())
        self.lines().clear()
        return out


QUIET = Quiet()
SERVER_ACTIONS = ("start", "stop", "restart", "backup", "cancel")
# the buttons whose success may come with a one-line cat, and how that cat feels about it
CAT_NOTES = {"start": ("excited", "happy", "proud", "party"), "stop": ("sleepy", "calm", "bored"),
             "restart": ("dizzy", "curious", "excited"), "backup": ("proud", "smug", "cool", "happy"),
             "invite": ("happy", "love", "wink", "excited")}
CAT_NOTE_CHANCE = 0.25


def terminal_script(server=None):
    """AppleScript lines that open the dashboard in a new Terminal window."""
    cmd = shlex.quote(str(ROOT / "mc")) + (f" -s {shlex.quote(server)}" if server else "")
    return ['tell application "Terminal" to activate', f'tell application "Terminal" to do script {platform.json_str(cmd)}']


def open_dashboard(server=None):
    args = ["osascript"]
    for line in terminal_script(server):
        args += ["-e", line]
    subprocess.run(args, capture_output=True)


class Failed(str):
    """A sentence that says something went wrong (so a quiet button, like a setting, still speaks up)."""


def _set(arg):
    """One edit from the Server settings page: "server<TAB>setting<TAB>value", through the same function as `mc set`."""
    name, key, value = (arg.split("\t") + ["", ""])[:3]
    if key not in pg.EDITABLE_KEYS:
        raise Fail(f"'{key}' can't be changed from the menu bar. Use: mc -s {name or 'NAME'} set {key or 'KEY'} VALUE")
    s = get_server(name)
    QUIET.take()
    how = settings_schema.apply(s, key, value)
    lines = QUIET.take()
    return (lines[-1] if lines else f"{name}: {key} = {value}") + (" Restart to apply." if how == "restart" else "")


def _do(action, arg, how):
    if action == "set":
        return _set(arg)
    if action == "invite":
        s = get_server(arg)
        platform.copy_to_clipboard(network.invite(s))              # the text `mc share` and the dashboard copy: hidden mode stays hidden
        return f"Invite for '{s.name}' copied. Paste it to your friends."
    if action == "copy":
        platform.copy_to_clipboard(arg)
        return ""
    if action == "dashboard":
        open_dashboard(arg or None)
        return ""
    if action == "portal":
        url = clean_portal(arg)
        if url is None:
            raise Fail("mc serv is not answering.")
        subprocess.run(["open", url], capture_output=True)
        return ""
    if action == "address":
        return f"mc serv address: {set_portal_address(arg)}"
    s = get_server(arg)
    QUIET.take()
    if action == "start":
        servers.start(s)
    elif action in ("stop", "restart"):
        if how == "warn":
            countdown.schedule(s, action, "1m")
        else:
            (servers.stop if action == "stop" else servers.restart)(s)
    elif action == "backup":
        backups.make_backup(s)
        backups.prune(s, s.inst.backup_keep, quiet=True)
    elif action == "cancel":
        countdown.cancel(s)
    else:
        raise Fail(f"Unknown action '{action}'.")
    lines = QUIET.take()
    return lines[-1] if lines else f"{s.name}: {action} done."


def perform(action, arg="", how="now"):
    """Run a button. Returns a sentence to show (empty for nothing to say). `how` is "warn" for a one minute countdown that tells
    the players first, else "now". Never raises: a failure comes back as its message."""
    try:
        return _do(action, arg, how)
    except Fail as e:
        return Failed(str(e))
    except Exception as e:                               # noqa: BLE001 - a bug in a button must not take the icon down
        errlog.record(e, ["menubar", action])
        return Failed(f"Something went wrong ({type(e).__name__}). Details: logs/mc-errors.log")


def run_async(action, arg="", how="now", done=None):
    """Run a button off the main thread (a start or a backup takes minutes) and tell the user how it went."""
    def work():
        message = perform(action, arg, how)
        quiet = not isinstance(message, Failed) and (action in ("copy", "dashboard", "portal", "address")
                                                     or (action == "set" and "Restart" not in message))
        if message and not quiet:                        # a setting changes with every tap of a stepper: only a problem or a restart is news
            if (not isinstance(message, Failed) and action in CAT_NOTES and cat.wanted() and random.random() < CAT_NOTE_CHANCE):
                message = f"{message}  {cat.tiny(CAT_NOTES[action])}"      # good news sometimes comes with a small cat
            platform.notify("Minecraft Local", message)
        if done:
            done(message)
    threading.Thread(target=work, daemon=True, name=f"menubar-{action}").start()


# ---------- when the icon lives ----------
def acquire():
    """Take the single-instance lock (held until this process ends; the OS drops it if we crash). None if an icon already runs."""
    f = open(LOCK, "a+", encoding="utf-8")
    try:
        platform.lock_fd(f.fileno())
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def running_pid():
    """The pid of the running icon, or None."""
    try:
        f = open(LOCK, "r+", encoding="utf-8")
    except OSError:
        return None
    with f:
        try:
            platform.lock_fd(f.fileno())
        except OSError:
            try:
                return int(f.read().strip())
            except ValueError:
                return None
        platform.unlock_fd(f.fileno())
        return None


def quit_at(last_alive, started):
    """The (monotonic) time the icon should leave if nothing is alive any more."""
    return max(last_alive + LINGER, started + FIRST_GRACE)


def alive(snap):
    """Something to show: a server that is up, starting, stopping or crashed (a crash stays on the icon until you deal with it),
    or the Docker VPN running."""
    return any(r.state != "stopped" or r.busy or r.countdown for r in snap.rows) or pg.vpn_up(snap)


def vpn_running():
    """The VPN container is up right now (asks Docker; only for the manual `mc menubar`)."""
    try:
        return vpn.enabled() and dk.available() and dk.state(vpn.VPN) == "running"
    except Exception:                                    # noqa: BLE001 - Docker being odd is not a reason to fail
        return False


def read_state():
    """The icon's state file: {"state": "running" | "exited", "pid", "beat", "revived": [...]}, or {} when there is none."""
    try:
        data = json.loads(STATE.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mark(state, pid=None):
    """Write the state file. "running" is the icon's heartbeat (it also says which process); "exited" says it left on purpose, so
    the agent does not bring it back. Never raises: bookkeeping is not worth an icon."""
    try:
        data = read_state()
        data.update(state=state, beat=time.time())
        if pid is not None:
            data["pid"] = pid
        write_json_atomic(STATE, data)
    except Exception:                                    # noqa: BLE001
        pass


def beat():
    """The icon is alive: refresh the heartbeat, unless this process has already said goodbye."""
    if not LEAVING and read_state().get("pid") == os.getpid():
        mark("running")


def mark_exit():
    """This process is leaving on purpose (Quit, or nothing left to show): write that down before the last heartbeat can say otherwise."""
    global LEAVING
    LEAVING = True
    mark("exited")


def supervise(now=None):
    """The agent calls this on every pass. If the icon died without saying goodbye (a crash, a kill) and it is meant to stay, or a
    server or the VPN is running, start it again: at most REVIVE_MAX times in REVIVE_WINDOW, so an icon that cannot stay up does not loop. Returns a
    sentence when it did something. Never raises."""
    try:
        now = time.time() if now is None else now
        data = read_state()
        if data.get("state") != "running" or running_pid():
            return None
        if now - data.get("beat", 0) < BEAT_STALE:       # starting, or restarting into new code: give it a moment
            return None
        names = core.session_names()
        if not (setting("menubar_stay", True) or any(s.up(names) for s in all_servers()) or setting("vpn_desired")):
            mark("exited")                               # nothing to show, so it would have left by itself
            return None
        recent = [t for t in data.get("revived", []) if now - t < REVIVE_WINDOW]
        if len(recent) >= REVIVE_MAX:
            if data.get("gave_up"):
                return None
            write_json_atomic(STATE, {**data, "gave_up": True})
            return f"the menu bar icon keeps dying ({REVIVE_MAX} times in {REVIVE_WINDOW // 60} minutes): not starting it again. See logs/menubar.log"
        if not ensure_running():
            return None
        write_json_atomic(STATE, {**data, "beat": now, "revived": [*recent, now], "gave_up": False})
        return "the menu bar icon had died; started it again"
    except Exception:                                    # noqa: BLE001 - a watchdog that fails must not take the agent with it
        return None


def import_problem():
    """None when the mcctl code on disk imports, else one line saying why not. The icon restarts into new code only when this is
    None: an exec into a file that is half saved would end the icon, and nothing would bring it back. Runs a second Python, so it
    belongs on a side thread."""
    try:
        r = subprocess.run([sys.executable, "-c", "import mcctl.cli, mcctl.menubar_mac"], cwd=ROOT, capture_output=True, text=True,
                           timeout=IMPORT_CHECK, env={**os.environ, "PYTHONPATH": str(ROOT)})
    except subprocess.TimeoutExpired:
        return f"checking took too long (over {IMPORT_CHECK} s)"
    except OSError as e:
        return f"could not run Python to check: {e}"
    if r.returncode == 0:
        return None
    lines = [x for x in r.stderr.strip().splitlines() if x.strip()]
    return lines[-1] if lines else f"Python exited with {r.returncode}"


def rotate_log():
    """Keep logs/menubar.log from growing for ever: past LOG_MAX it becomes menubar.log.1 (one older copy is kept)."""
    try:
        if LOG.stat().st_size > LOG_MAX:
            os.replace(LOG, LOG.with_name(LOG.name + ".1"))
    except OSError:
        pass


def ensure_running(stay=False, force=False):
    """Show the icon (start it in the background) unless it is up already. Called whenever a server starts. Does nothing off a
    Mac, without PyObjC, or when `mc menubar off` was chosen (force=True, from `mc menubar`, skips that last check). Never raises."""
    try:
        if os.environ.get("MC_NO_MENUBAR") or not platform.IS_MAC or not available():
            return False
        if not force and not setting("menubar", True):
            return False
        if running_pid():
            return False
        LOG.parent.mkdir(exist_ok=True)
        rotate_log()
        with open(LOG, "ab") as log:
            subprocess.Popen([agent.python_bin(), "-m", "mcctl", "menubar", "run", *(["--stay"] if stay else [])], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             env={**os.environ, "PYTHONPATH": str(ROOT)})
        return True
    except Exception:                                    # noqa: BLE001 - a missing icon must never keep a server from starting
        return False


def start(stay=False):
    """`mc menubar`: show the icon now."""
    if not platform.IS_MAC:
        die("The menu bar icon is for macOS only.")
    if not available():
        die("The menu bar icon needs PyObjC. Run ./install.sh once (it installs it on a Mac), then try again.")
    if running_pid():
        ok(f"The menu bar icon is already running (pid {running_pid()}).")
        info("Not visible? Look at where it put itself: mc menubar status    Start it fresh: mc menubar restart")
        return show_hint()
    stays = stay or bool(setting("menubar_stay", True))
    if not stays and not any(s.up() for s in all_servers()) and not vpn_running():
        info("No server or VPN is on, so the icon would leave again in a moment. It appears by itself when either starts.")
        info("To keep it anyway: mc menubar --stay")
        return
    if not ensure_running(stay, force=True):
        die(f"Couldn't start the menu bar icon. See {LOG.relative_to(ROOT)}")
    for _ in range(STARTUP_CHECKS):                          # the process has to still be there a moment later
        time.sleep(0.2)
    pid = running_pid()
    if not pid:
        info("The icon started but is not running any more. The end of its log:")
        for line in log_tail():
            info("  " + line)
        die(f"The menu bar icon stopped right after it started. Full log: {LOG.relative_to(ROOT)}")
    ok(f"Menu bar icon started (pid {pid})." + (" It stays until you quit it from its menu." if stays else
                                                " It leaves when the last server stops, or from its menu."))
    show_hint()


def show_hint():
    info("Can't see it? The menu bar may be full or hiding items: check your menu bar manager's hidden section (the << chevron),")
    info("hold Command and drag other icons away, and look in System Settings > Menu Bar > Allow in the Menu Bar for \"Python\".")


def log_tail(lines=12):
    """The last lines of the icon's own log (its errors land there), or [] when there is none."""
    try:
        return LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def status():
    """`mc menubar status`: is it running, since when, and where did it put itself (its own position lines from the log)."""
    pid = running_pid()
    state = read_state()
    if not pid:
        info("The menu bar icon is not running. Show it: mc menubar --stay")
        if state.get("state") == "running":                  # it never said goodbye: a crash, or a kill
            info("It did not leave on purpose (a crash or a kill).")
            info("The background agent starts it again within a minute, if it stays with nothing running or a world or the VPN is on.")
        return False
    try:
        proc = psutil.Process(pid)
        info(f"Running: pid {pid}, up {fmt_age(time.time() - proc.create_time()).replace(' ago', '')}, {proc.status()}")
    except psutil.Error:
        info(f"Running: pid {pid}")
    if state.get("beat"):
        recent = [t for t in state.get("revived", []) if time.time() - t < REVIVE_WINDOW]
        info(f"  heartbeat {fmt_age(time.time() - state['beat'])}"
             + (f"; the agent brought it back {plural(len(recent), 'time')} in the last {REVIVE_WINDOW // 60} minutes" if recent else ""))
    lines = log_tail(400)
    mine = [x for x in lines if x.startswith("menubar:")]
    for line in mine[-3:] or ["(no position line in logs/menubar.log yet: this icon is from before the update; run: mc menubar restart)"]:
        info("  " + line)
    verdict = position_verdict(mine)
    if verdict:
        info("Verdict: " + verdict)
    other = [x for x in lines if not x.startswith("menubar:") and not any(n in x for n in HARMLESS)][-8:]
    if other:
        info("Other lines at the end of logs/menubar.log (errors land here):")
        for line in other:
            info("  " + line)
    return True


HARMLESS = ("Task policy set failed",)      # macOS prints this for every Python GUI process; it means nothing


def position_verdict(mine):
    """The newest "status item" line from the icon's log, in plain words (None when there isn't one with real numbers yet)."""
    found = [dict(re.findall(r"(\w+)=(\S+)", x)) for x in mine if x.startswith("menubar: status item")]
    found = [f for f in found if f.get("h", "0") != "0"]               # the first line is written before the menu bar has laid out
    if not found:
        return None
    f = found[-1]
    try:
        drawn, errors = int(f.get("drawn", -1)), int(f.get("draw_errors", 0))
        x, width = int(f["x"]), int(f["screen_w"])
    except (KeyError, ValueError):
        return None
    if f.get("visible") == "False":
        return "macOS has the icon switched off: System Settings > Menu Bar > Allow in the Menu Bar, find Python and turn it on."
    if errors:
        return f"The drawing code failed {errors} time(s): the traceback is in logs/menubar.log (shown below)."
    if drawn == 0:
        return ("macOS never drew the icon, so it is hidden or clipped: the menu bar is full (the notch hides what does not fit) or a menu bar "
                "manager is hiding it. Quit or hide a few other menu bar icons. Until it draws the bar shows the letters MC.")
    if f.get("behind_notch") == "yes":
        return (f"The icon is behind the notch (x={x}, the visible part starts at {f.get('notch_right', '?')}): make room by quitting or hiding "
                "a few other menu bar icons.")
    near = ""
    if f.get("notch_right", "").lstrip("-").isdigit() and x - int(f["notch_right"]) < 80:
        near = ", just right of the notch"
    return (f"The icon is on screen at x={x} of {width}{near}, in the top bar, and was drawn {drawn} time(s) without errors. If you still don't see "
            "it, look at that spot: another item or your menu bar manager may be covering it.")


def preview():
    """`mc menubar preview`: draw the icon and every page with the real drawing code into PNG files, so what it really looks like
    can be seen (and sent). Uses your actual servers' state."""
    if not platform.IS_MAC:
        die("The menu bar icon is for macOS only.")
    if not available():
        die("The menu bar icon needs PyObjC. Run ./install.sh once (it installs it on a Mac), then try again.")
    out = ROOT / "logs" / "menubar-preview"
    out.mkdir(parents=True, exist_ok=True)
    collector = Collector()
    collector.snapshot(force_slow=True)
    for _ in range(50):                                      # Docker, the VPN and the history come on a side thread
        if not collector._slow_busy:
            break
        time.sleep(0.2)
    snap = collector.snapshot()
    from . import menubar_mac
    files = menubar_mac.preview(str(out), snap)
    ok(f"Drew {len(files)} pictures into {out.relative_to(ROOT)}")
    subprocess.run(["open", str(out)], capture_output=True)  # show the folder
    info("Drag a few of them into the chat to show how it really looks. The icon itself: icon-36-good.png")


def restart(stay=False):
    """`mc menubar restart`: take the icon away and show it again (a new process, the newest code)."""
    stop()
    for _ in range(25):                                      # the old process lets go of its lock when it ends
        if not running_pid():
            break
        time.sleep(0.2)
    start(stay)


def stop():
    """`mc menubar stop`: take the icon away now. Returns True if one was running."""
    pid = running_pid()
    stopped = False
    if pid:
        try:
            proc = psutil.Process(pid)
            if "menubar" in " ".join(proc.cmdline()):    # else the pid was reused by something else: leave it alone
                proc.terminate()
                stopped = True
        except psutil.Error:
            pass
    for _ in range(20 if stopped else 0):                # let it go first: its last heartbeat must not come after the goodbye
        if not running_pid():
            break
        time.sleep(0.1)
    mark("exited")                                       # the user's call: the agent must not bring it back
    return stopped


def restarted_itself():
    """This process took the place of an icon (it exec'd into new code, keeping its pid), which can leave the new status item
    unplaced behind the notch. An icon that was started afresh for that reason says no, so there is no loop."""
    if os.environ.pop(FRESH_ENV, None):
        return False
    before = read_state()
    return before.get("state") == "running" and before.get("pid") == os.getpid()


def start_fresh(lock, stay=False):
    """Hand over to a brand new icon process. None when it was started (this one should now end, without a goodbye); else the lock,
    taken again, and this icon carries on."""
    global LEAVING
    LEAVING = True                                           # no more heartbeats: the state file is the new icon's now
    try:
        lock.close()
        with open(LOG, "ab") as log:
            subprocess.Popen([agent.python_bin(), "-m", "mcctl", "menubar", "run", *(["--stay"] if stay else [])], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             env={**os.environ, "PYTHONPATH": str(ROOT), FRESH_ENV: "1"})
        return None
    except Exception as e:                                   # noqa: BLE001 - staying behind the notch beats being gone
        errlog.record(e, ["menubar", "fresh start"])
        LEAVING = False
        return acquire()


def run(stay=False):
    """The icon's process (`mc menubar run`): holds the lock and runs the Cocoa loop until it is time to go."""
    if not platform.IS_MAC:
        die("The menu bar icon is for macOS only.")
    if not available():
        die("The menu bar icon needs PyObjC. Run ./install.sh once (it installs it on a Mac), then try again.")
    lock = acquire()
    if lock is None:
        return info("The menu bar icon is already running.")
    core.set_reporter(QUIET)
    from . import menubar_mac                            # imported before the state file says "running": code that cannot even load is no crash to retry
    restarted = restarted_itself()                       # before the state file is written over
    mark("running", os.getpid())
    menubar_mac.main(lock, stay, restarted)
