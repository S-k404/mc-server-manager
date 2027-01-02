"""Shared paths, reporting, settings, HTTP helpers, and the Server model."""
import contextlib
import errno
import hashlib
import http.client as _httpclient
import json
import os
import random
import re
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, loaders, platform
from .atomic import append_log, write_atomic, write_json_atomic  # noqa: F401  (re-exported: core.write_json_atomic)
from .rcon import Rcon, RconError, RconTimeout
from .redact import redact

ROOT = Path(os.environ.get("MC_HOME") or Path(__file__).resolve().parent.parent)
SERVERS = ROOT / "servers"
BACKUPS = ROOT / "backups"
RUNTIME = ROOT / "runtime"
TUNNEL_DIR = ROOT / "tunnel"
SETTINGS_FILE = ROOT / ".mc-settings.json"
TMUX = platform.tmux_path()
UA = "mc-server-manager/3.0 (+https://github.com/S-k404/mc-server-manager)"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LOG_FILE = ROOT / "logs" / "mc.log"          # one line per result or warning, from the CLI, the dashboard and the agent alike
LOG_MAX = 1_000_000                          # rotated at 1 MB; mc.log.1 to .3 are the older ones


# ---------- reporting ----------
class Fail(Exception):
    """Abort the current action with a user-facing message."""


class Busy(Fail):
    """Another operation already holds the lock (a backup is running, the agent is mid-restart, ...)."""


class Refused(Fail):
    """mc would not do it (the world is somebody else's): nothing was tried, so it is not a failure to report."""


def die(msg):
    raise Fail(msg)


class Reporter:
    """Where progress/results go. The CLI prints with Rich; the dashboard swaps in its own."""

    def ok(self, msg): print("[ok] " + msg)
    def warn(self, msg): print("! " + msg)
    def info(self, msg): print(msg)
    def heading(self, msg): print(msg)
    def progress(self, msg): print(msg, end="", flush=True)
    def download_start(self, name, total=None): pass
    def download_progress(self, name, got, total=None): pass
    def download_finish(self, name): pass
    def batch_start(self, description, total, status=""): return None
    def batch_update(self, completed=None, advance=None, total=None, status=None): pass
    def batch_print(self, msg): self.info(msg)
    def batch_finish(self, status="Done"): pass


_reporter = Reporter()


def set_reporter(r):
    global _reporter
    _reporter = r


def log_line(kind, text):
    """Add one line to logs/mc.log: time | process id | which command | kind | what happened. Secrets and addresses are removed
    first, newlines can't forge a second line, and it never raises: the log must not be the reason anything fails."""
    try:
        who = " ".join(sys.argv[1:3]) or Path(sys.argv[0]).stem or "mc"
        what = " ".join(str(text).split())[:500]
        append_log(LOG_FILE, redact(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} | {os.getpid()} | mc {who} | {kind} | {what}\n"), LOG_MAX, 3)
    except Exception:
        pass


def ok(msg):
    log_line("ok", msg)
    _reporter.ok(msg)


def warn(msg):
    log_line("warn", msg)
    _reporter.warn(msg)


def info(msg): _reporter.info(msg)
def head(msg): _reporter.heading(msg)
def progress(msg): _reporter.progress(msg)
def batch_start(description, total, status=""): return _reporter.batch_start(description, total, status)
def batch_update(completed=None, advance=None, total=None, status=None): _reporter.batch_update(completed, advance, total, status)
def batch_print(renderable): _reporter.batch_print(renderable)
def batch_finish(status="Done"): _reporter.batch_finish(status)


# ---------- safe writes, locks, disk space ----------
_held = threading.local()


def _holder(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8", errors="replace") or "{}")
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def file_lock(path, what, wait=10.0, label="this"):
    """An exclusive lock on `path` (flock: released by the OS even if the process dies, so there is never a stale lock).
    Windows keeps the lock file somewhere else (platform.lock_path), but callers always name it by `path`.
    Waits up to `wait` seconds, then raises Busy naming what holds it. Re-entrant for the same thread, so stop() inside
    restart(), or a backup inside stop(), is fine."""
    path = Path(path)
    held = _held.__dict__.setdefault("locks", {})
    if str(path) in held:
        held[str(path)][1] += 1
        try:
            yield
        finally:
            held[str(path)][1] -= 1
        return
    lock_file = platform.lock_path(path, ROOT)
    gone = f"{label} doesn't exist any more (its folder is gone)."
    try:
        if lock_file != path:
            lock_file.parent.mkdir(exist_ok=True)
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
    except FileNotFoundError:
        raise Fail(gone) from None
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                platform.lock_fd(fd, blocking=False)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    raise
                if time.monotonic() >= deadline:
                    h = _holder(lock_file)
                    since = f", started {int(time.time() - h['since'])} s ago" if h.get("since") else ""
                    raise Busy(f"Another operation is already running on {label}: {h.get('what', 'something')}{since}. "
                               "Try again when it finishes.") from None
                time.sleep(0.2)
        if not path.parent.is_dir():                # a lock file kept elsewhere opens even when the folder was deleted or renamed
            raise Fail(gone)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps({"pid": os.getpid(), "what": what, "since": time.time()}).encode())
        held[str(path)] = [fd, 1]
        try:
            yield
        finally:
            del held[str(path)]
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
    finally:
        with contextlib.suppress(OSError):
            platform.unlock_fd(fd)
        os.close(fd)


def lock_busy(path):
    """What currently holds the lock on `path` (a sentence), or None when it is free. Never holds it afterwards."""
    path = Path(path)
    lock_file = platform.lock_path(path, ROOT)
    if str(path) in _held.__dict__.get("locks", {}) or not lock_file.exists():
        return None
    fd = os.open(lock_file, os.O_RDWR)
    try:
        try:
            platform.lock_fd(fd, blocking=False)
        except OSError:
            h = _holder(lock_file)
            return h.get("what") or "something"
        platform.unlock_fd(fd)
        return None
    finally:
        os.close(fd)


def free_gb(path):
    """Free disk space (GB) where `path` would be written; walks up to the nearest folder that exists."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free / 2**30


def need_gb(*sizes_bytes):
    """How much free space an operation should have: 1.2 times the data it writes, but never less than 2 GB."""
    return max(2.0, 1.2 * sum(sizes_bytes) / 2**30)


def require_disk(path, need, what):
    """Refuse (before touching anything) when `path` has less than `need` GB free."""
    free = free_gb(path)
    if free < need:
        die(f"Not enough free disk space to {what}: {free:.1f} GB free, about {need:.1f} GB needed. "
            "Free some space (or move the mc folder to a bigger disk) and try again.")


# ---------- tool-wide settings ----------
def setting(key, default=None):
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8", errors="replace")).get(key, default)
    except (OSError, ValueError):
        return default


def save_setting(key, value):
    with file_lock(ROOT / ".mc-settings.lock", "saving a setting", wait=5, label="the settings file"):
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            data = {}
        data[key] = value
        secret = data.get("webhook_url") or data.get("curseforge_key")
        write_json_atomic(SETTINGS_FILE, data, mode=0o600 if secret else None)


# ---------- .properties files ----------
# server.properties and the mods' configs are read and edited as bytes, one line at a time. They may hold text in more than one
# encoding (UTF-8 now, the Windows code page from an older mc, Latin-1 from a person's editor), and a setting that changes one line
# must not touch the bytes of any other, so the file is never decoded and re-encoded as a whole.
def _decode_line(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")       # an older file: show it as the Windows code page would


def properties(path):
    """The key=value pairs of a .properties file as a dict (empty when the file isn't there). Never fails on bytes that aren't UTF-8."""
    path = Path(path)
    out = {}
    if path.exists():
        for raw in path.read_bytes().splitlines():          # bytes.splitlines() splits on LF, CRLF and CR only
            line = _decode_line(raw)
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k] = v
    return out


def set_property(path, key, value):
    """Set `key` in a .properties file (created if missing): the line is replaced, or added at the end. Every other line keeps its
    bytes and its line ending; the new line is UTF-8 and ends like the file's other lines."""
    path = Path(path)
    data = path.read_bytes() if path.exists() else b""
    prefix = f"{key}=".encode()
    new = prefix + str(value).encode("utf-8")
    lines, found = [], False
    for raw in data.splitlines(keepends=True):
        if raw.startswith(prefix):
            raw, found = new + raw[len(raw.rstrip(b"\r\n")):], True
        lines.append(raw)
    if not found:
        eol = b"\r\n" if b"\r\n" in data else b"\n"
        if data and not data.endswith((b"\n", b"\r")):
            lines.append(eol)
        lines.append(new + eol)
    write_atomic(path, b"".join(lines))


# ---------- system ----------
_SESSIONS = (0.0, frozenset())      # when tmux was last asked about every session, and what it said
SESSIONS_TTL = 0.8                  # seconds; anything that starts or ends a session clears it at once
SESSION_CHANGES = {"new-session", "kill-session", "kill-server", "rename-session", "new", "kill-ses"}


TMUX_MISSING = ("tmux isn't installed, and mc runs every server inside it. Install it: "
                "brew install tmux (macOS) or sudo apt install tmux (Linux), then try again.")


def tmux_env():
    """The environment every tmux call gets: without TMUX and TMUX_PANE. Run from inside another tmux, mc would otherwise ask THAT
    server and call a running world stopped (and could start it a second time). TMUX_TMPDIR stays: it says where the default
    server's socket is."""
    return {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}


def default_tmux_socket():
    """Where the tmux server mc talks to listens (not Windows)."""
    return os.path.realpath(os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}", "default"))


def tmux_socket_of(pid):
    """The socket of the tmux server process `pid` runs in, or None. Only the TMUX variable is read from its environment."""
    import psutil
    try:
        return psutil.Process(pid).environ().get("TMUX", "").split(",")[0] or None
    except (psutil.Error, OSError):
        return None


def _is_java(proc):
    return (proc.info.get("name") or "").lower().startswith("java")


def _scan_java():
    """{(device, inode) of its working folder: pid} for every Java process this user can see, leaving out the ones this very
    process is running (an installer, a world upgrade)."""
    import psutil
    found, me = {}, os.getpid()
    for proc in psutil.process_iter(["name"]):
        try:
            if not _is_java(proc) or me in (a.pid for a in proc.parents()):
                continue
            st = os.stat(proc.cwd())
        except (psutil.Error, OSError):
            continue
        found[(st.st_dev, st.st_ino)] = proc.pid
    return found


# A scan costs about 30 ms of CPU on a busy Mac, and the menu bar asks every second while something starts, so what it found is
# kept for a while. Anything about to change a world looks again first (forget_java: every op_lock does it).
JAVA_TTL = 5.0
_JAVA = (0.0, {})                   # (when it was read, what _scan_java found)


def forget_java():
    global _JAVA
    _JAVA = (0.0, {})


def java_folders():
    """_scan_java(), shared by the questions that come within JAVA_TTL of each other."""
    global _JAVA
    at, found = _JAVA
    if not at or time.monotonic() - at >= JAVA_TTL:
        found = _scan_java()
        _JAVA = (time.monotonic(), found)
    return found


def tmux(*args, capture=False):
    """Run a tmux command. Without tmux installed there are no sessions (status, the dashboard and the agent just see nothing running);
    only starting a server, which needs one, stops with a sentence on how to install it."""
    global _SESSIONS
    if args and args[0] in SESSION_CHANGES:
        _SESSIONS = (0.0, frozenset())              # the next question must ask tmux again
        forget_java()
    try:
        return subprocess.run([TMUX, *args], capture_output=capture, text=True, env=tmux_env())
    except FileNotFoundError:
        if args and args[0] in ("new-session", "new"):
            die(TMUX_MISSING)
        return subprocess.CompletedProcess([TMUX, *args], 127, "", "tmux: not found")


def session_names():
    """Names of every tmux session, in one call (the dashboard asks about all servers at once instead of one tmux each)."""
    global _SESSIONS
    r = tmux("list-sessions", "-F", "#{session_name}", capture=True)
    names = set(r.stdout.split()) if r.returncode == 0 else set()
    _SESSIONS = (time.monotonic(), frozenset(names))
    return names


def recent_session_names():
    """Like session_names() but a burst of questions (a settings list asks 'is it running?' dozens of times) shares one tmux call."""
    at, names = _SESSIONS
    if time.monotonic() - at < SESSIONS_TTL:
        return names
    return session_names()


def dir_size(path):
    """Bytes in every file under `path` (symlinks not followed). os.scandir keeps the type and size from the directory read, which
    makes this several times faster than walking with pathlib on a world of tens of thousands of files."""
    total, stack = 0, [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def port_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout):
            return True
    except OSError:
        return False


# ---------- http ----------
# Every network call in mc goes through http / http_text / download (the exceptions are alerts.py: a webhook must give up after
# 6 s, and llm.py: it only talks to localhost). They retry what a second try can fix and turn what is left into a sentence.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
TRIES = 3
BACKOFF = (1.0, 3.0)                    # seconds before try 2 and try 3 (plus a little jitter)
MAX_RETRY_AFTER = 30.0


class Truncated(ConnectionError):
    """The server closed the connection before the whole file arrived (http.client does not always say so)."""


_TRANSIENT = (urllib.error.URLError, TimeoutError, ConnectionError, _httpclient.HTTPException, ssl.SSLError)


def _pause(seconds):
    time.sleep(seconds)


def _retry_after(err):
    try:
        return min(MAX_RETRY_AFTER, max(0.0, float(err.headers.get("Retry-After"))))
    except (AttributeError, TypeError, ValueError):
        return None


def _permanent(err):
    """A failure that a second try cannot fix (a certificate that does not verify)."""
    return isinstance(getattr(err, "reason", err), ssl.SSLCertVerificationError)


def _with_retries(fn, tries=TRIES):
    """fn() with transient failures retried: connection trouble, timeouts, and HTTP 429/500/502/503/504 (honouring Retry-After).
    Other HTTP errors (404 and friends: callers rely on them) are raised at once. After the last try the last error is raised."""
    for attempt in range(tries):
        last = attempt == tries - 1
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUS or last:
                raise
            wait = _retry_after(e)
        except _TRANSIENT as e:
            if last or _permanent(e):
                raise
            wait = None
        _pause(wait if wait is not None else BACKOFF[min(attempt, len(BACKOFF) - 1)] + random.uniform(0, 0.5))


def _host(url):
    return urllib.parse.urlparse(url).netloc or url


def _gave_up(e, url, what="reaching"):
    """A sentence for an error that survived the retries (always raises Fail)."""
    host = _host(url)
    if isinstance(e, urllib.error.HTTPError):
        if e.code in RETRY_STATUS:
            die(f"{host} is having trouble (HTTP {e.code}); try again in a minute.")
        die(f"{host} refused the request (HTTP {e.code} {e.reason}).")
    die(f"Network error {what} {host}: {getattr(e, 'reason', None) or e}")


def _fetch(url, timeout, data=None, headers=None):
    """The bytes of a reply. HTTP errors other than 429/5xx are raised as urllib.error.HTTPError (callers check for 404)."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})

    def get():
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    try:
        return _with_retries(get)
    except urllib.error.HTTPError as e:
        if e.code in RETRY_STATUS:
            _gave_up(e, url)
        raise
    except (OSError, _httpclient.HTTPException) as e:
        _gave_up(e, url)


def http(url, data=None, headers=None):
    """JSON from `url` (POSTing `data` as JSON when given)."""
    body = json.dumps(data).encode() if data is not None else None
    raw = _fetch(url, 20, body, {"Content-Type": "application/json", **(headers or {})})
    if not raw.strip():
        return None                                                  # 204 No Content and friends
    try:
        return json.loads(raw)
    except ValueError:
        die(f"Unexpected reply from {_host(url)}: it did not send JSON. A Wi-Fi sign-in page or a firewall may be in the way.")


def http_text(url):
    """A small text file (e.g. a maven `.sha1`), stripped; dies with a clear message when it can't be fetched."""
    return _fetch(url, 20).decode(errors="replace").strip()


def download(url, dest, sha1_expected=None, sha256_expected=None, max_bytes=None):
    """Download to dest atomically (retrying a dropped connection); verify sha1 and/or sha256 when given. A hash mismatch is never
    retried. `max_bytes` stops the download as soon as it is clearly too big (the size announced, or what has arrived), so a wrong
    link to a huge file doesn't fill the disk before anything is checked."""
    dest = Path(dest)
    require_disk(dest.parent, 2.0, f"download {dest.name}")
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})

    def fetch():
        with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
            want = r.headers.get("Content-Length")
            total = int(want) if want and want.isdigit() else None
            _reporter.download_start(dest.name, total)
            if max_bytes and total and total > max_bytes:
                _reporter.download_finish(dest.name)
                die(f"{dest.name} is {total / 1e6:.0f} MB, more than the {max_bytes / 1e6:.0f} MB allowed; not downloading it.")
            got = 0
            try:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    got += len(chunk)
                    _reporter.download_progress(dest.name, got, total)
                    if max_bytes and got > max_bytes:
                        die(f"{dest.name} is bigger than the {max_bytes / 1e6:.0f} MB allowed; stopped downloading it.")
            finally:
                _reporter.download_finish(dest.name)
            if want and want.isdigit() and got != int(want):
                raise Truncated(f"got {got} of {want} bytes")
    try:
        try:
            _with_retries(fetch)
        except urllib.error.HTTPError as e:
            _gave_up(e, url)
        except (OSError, _httpclient.HTTPException) as e:
            die(f"Download failed for {dest.name}: {getattr(e, 'reason', None) or e}")
        if sha1_expected and sha1(tmp) != sha1_expected.lower() or sha256_expected and sha256(tmp) != sha256_expected.lower():
            die(f"Checksum mismatch downloading {dest.name}; nothing installed.")
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)                                  # Fail, Ctrl-C, a full disk: never leave a half file behind
        raise
    return dest


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Commands that are harmless to run twice. When RCON times out on one of these the console may be tried as well; any other command
# (give, tp, kick, op ...) that RCON already holds must not be sent again.
IDEMPOTENT = ("list", "tick query", "seed", "time query", "worldborder get", "banlist", "whitelist list", "data get",
              "forceload query", "locate", "save-on", "save-off", "save-all", "chunky progress")


def is_idempotent(command):
    command = command.strip().lower()
    return any(command == c or command.startswith(c + " ") for c in IDEMPOTENT)


def safe_filename(name, what="file name"):
    """`name` if it is a plain file name: no folder parts, not '.', '..' or empty. A name that came from a website (a mod's file
    name) or from a prompt must never be able to leave the folder it is joined to."""
    if not isinstance(name, str) or name in ("", ".", "..") or Path(name).name != name or "\\" in name or "\x00" in name:
        die(f"Refusing the unsafe {what} {name!r}.")
    return name


def strip_log_prefix(line):
    return re.sub(r"^\[[\d:]+\] \[[^\]]+\]: ", "", line)


ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
PLAYER_LIST_RE = re.compile(r"(?:of a max of (\d+) )?players online:?[ \t]*(.*)")


def parse_player_list(reply):
    """(max_players or None, [names]) from a `list` reply, or None if it isn't one.

    Stays on the reply's own line: a console-fallback reply is several log lines, and an empty list
    must not pick up the next line as a player name."""
    cleaned = ANSI_RE.sub("", reply or "")
    m = PLAYER_LIST_RE.search(cleaned)
    if not m:
        return None
    return (int(m.group(1)) if m.group(1) else None), [n.strip() for n in m.group(2).split(",") if n.strip()]


# ---------- servers ----------
_rcon_clients = {}
_rcon_lock = threading.Lock()


MCSERVE_MARKER = ".mcserve-run.json"   # written by mcserve while it runs a world (shared MC_HOME contract v1)
MCSERVE_KEY = "mcserve"                # mcserve's own data in instance.json: kept on save, dropped from a copy


class Server:
    """One server instance living in servers/<name>/."""

    def __init__(self, name):
        self.name = name
        self.dir = SERVERS / name
        self.cfg_path = self.dir / "instance.json"
        self.state_dir = self.dir / ".mc"

    # ----- config -----
    @property
    def inst(self):
        return config.load(self.cfg_path)

    def update(self, **changes):
        with file_lock(self.dir / ".mc-config.lock", "saving settings", wait=5, label=f"'{self.name}'"):
            inst = self.inst                     # read, change and write under one lock: the agent and the CLI both do this
            for k, v in changes.items():
                setattr(inst, k, v)
            config.save(self.cfg_path, inst)
        return inst

    @contextlib.contextmanager
    def op_lock(self, what, wait=10.0):
        """Hold this server's operation lock: only one of start / stop / backup / restore / upgrade / rename / import runs at a
        time, whether it came from the CLI, the dashboard or the agent. Raises Busy (a Fail) after `wait` seconds."""
        with file_lock(self.dir / ".mc-lock", what, wait, label=f"'{self.name}'"):
            forget_java()                    # whatever is done under this lock must see the Java processes as they are now
            yield

    def busy(self):
        """What is running on this server right now (a sentence), or None."""
        return lock_busy(self.dir / ".mc-lock")

    @property
    def version(self):
        return self.inst.mc_version

    @property
    def loader(self):
        return self.inst.loader

    @property
    def label(self):
        inst = self.inst
        return f"{inst.mc_version} {inst.loader.capitalize()}"

    # ----- server.properties -----
    def props(self):
        return properties(self.dir / "server.properties")

    def prop(self, key, default=""):
        return self.props().get(key, default)

    def has_prop(self, key):
        return key in self.props()

    def set_prop(self, key, value):
        """Change one line of server.properties (see set_property: every other line keeps its bytes). Read, change and write happen
        under the config lock and the file is replaced atomically, so two changes made at once (the agent and a person) can't lose
        one, and a crash can't leave half a file."""
        with file_lock(self.dir / ".mc-config.lock", "saving settings", wait=5, label=f"'{self.name}'"):
            set_property(self.dir / "server.properties", key, value)

    @property
    def port(self):
        return int(self.prop("server-port", str(self.inst.port)))

    # ----- process & state -----
    @property
    def session(self):
        return f"mc-{self.name}"

    @property
    def runtime(self):
        return self.inst.runtime

    @property
    def docker(self):
        return self.runtime == "docker"

    @property
    def container(self):
        return f"minecraftvps-{self.name}"

    # ----- mcserve (the web portal that can share this MC_HOME; see README "Using with mcserve") -----
    def _mcserve_marker(self):
        """What mcserve's run marker says, live or stale; {} when there is none or it can't be read."""
        try:
            m = json.loads((self.dir / MCSERVE_MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return m if isinstance(m, dict) else {}

    def mcserve_run(self):
        """mcserve's run marker (servers/<name>/.mcserve-run.json) when mcserve runs this world right now, else None. Live means
        its native process is alive, or its container is running/restarting. A stale marker is ignored and never deleted: mcserve
        cleans up its own. Docker being down or slow can't block this for long (container.quiet has a timeout)."""
        m = self._mcserve_marker()
        if not m:
            return None
        if m.get("runtime") == "docker":
            name = m.get("container")
            if not isinstance(name, str) or not name:
                return None
            from . import container as dk
            return m if dk.state(name) in ("running", "restarting") else None
        pid = m.get("pid")
        if type(pid) is not int or pid <= 0:
            return None
        import psutil
        if not psutil.pid_exists(pid):
            return None
        started = m.get("started")
        try:
            born = psutil.Process(pid).create_time()
        except psutil.Error:
            return m                                    # it exists but can't be looked at: believe the marker
        if isinstance(started, (int, float)) and born > started + 60:
            return None                                 # younger than the marker: the number was reused (after a reboot)
        return m

    def owner(self, sessions=None):
        """Who runs this world now: "mcserve" (a live mcserve marker), "mc" (mc's own tmux session, Windows process or
        container), "elsewhere" (Java is running in its folder but none of those have it) or None (nobody: it is stopped)."""
        if self.mcserve_run() is not None:
            return "mcserve"
        if self._mc_up(sessions):
            return "mc"
        return "elsewhere" if self.stray() is not None else None

    def refuse_if_mcserve(self):
        """The tool that started a world owns it: mc doesn't start, stop or change files of a world mcserve runs."""
        if self.mcserve_run() is not None:
            raise Refused(f"'{self.name}' is running under mcserve; stop it from the mcserve portal.")

    def up(self, sessions=None):
        """Process alive: mc's own process (see _mc_up), a live mcserve run (mcserve_run), or Java working in this world's folder
        that neither knows about (stray). All of them count, so everything that wants a stopped server (start, restore, rename,
        upgrade...) leaves it alone."""
        return self._mc_up(sessions) or self.mcserve_run() is not None or self.stray() is not None

    def stray(self):
        """The pid of a Java process working in this world's folder, or None. It is how a world is still seen when it was started
        from inside another tmux, by hand, or lost its session."""
        try:
            st = os.stat(self.dir)
        except OSError:
            return None
        pid = java_folders().get((st.st_dev, st.st_ino))
        if pid is None:
            return None
        import psutil
        return pid if psutil.pid_exists(pid) else None

    def elsewhere(self):
        """A sentence saying where this world runs when it is running but mc's tmux, Docker and mcserve don't have it, else None."""
        if self._mc_up() or self.mcserve_run() is not None:
            return None
        pid = self.stray()
        if pid is None:
            return None
        sock = tmux_socket_of(pid)
        if sock and os.path.realpath(sock) != default_tmux_socket():
            return (f"'{self.name}' is running on another tmux server. See it with: "
                    f"tmux -S {shlex.quote(sock)} attach -t {self.session}")
        return f"'{self.name}' is running outside mc (Java process {pid})."

    def _mc_up(self, sessions=None):
        """mc's own process is alive: the tmux session (or Windows process) exists, or the container is running/restarting.
        `sessions` (from session_names()) lets a caller that checks many servers share one tmux call. Windows has no tmux and ignores it."""
        if self.docker:
            from . import container as dk
            return dk.state(self.container) in ("running", "restarting")
        if platform.IS_WIN:
            from . import winrunner
            return winrunner.is_running(self)
        return self.session in (sessions if sessions is not None else recent_session_names())

    def listening(self, timeout=0.5):
        """The server answers on its port. For Docker that's the container's own healthcheck, because Docker
        publishes the port on the host before the server inside is ready. A world mcserve runs: its own container's healthcheck
        when it has one, else the port."""
        m = self.mcserve_run()
        if m is not None:
            if m.get("runtime") == "docker":
                from . import container as dk
                health = dk.health(m["container"])
                if health not in ("none", "missing"):
                    return health == "healthy"
            return port_open("127.0.0.1", self.port, timeout)
        if self.docker:
            from . import container as dk
            return dk.health(self.container) == "healthy"
        return port_open("127.0.0.1", self.port, timeout)

    def accepting(self):
        if not self.up():
            return False
        if self.listening(0.5):
            return True
        p = self.props()
        if p.get("enable-rcon") == "true":
            port = self.inst.rcon_port or int(p.get("rcon.port", 0) or 0) or 25575
            if port and port_open("127.0.0.1", port, 0.5):
                return True
        return False

    def last_exit(self):
        if self.docker:
            from . import container as dk
            return dk.exit_code(self.container)
        p = self.state_dir / "exit"
        try:
            return int(p.read_text(encoding="utf-8", errors="replace").strip())
        except (OSError, ValueError):
            return None

    def started_at(self):
        m = self.mcserve_run()
        if m is not None:
            started = m.get("started")
            return float(started) if isinstance(started, (int, float)) and not isinstance(started, bool) else None
        if self.docker:
            from . import container as dk
            return dk.started_at(self.container)
        p = self.state_dir / "started"
        try:
            return float(p.read_text(encoding="utf-8", errors="replace").strip())
        except (OSError, ValueError):
            return None

    def state(self, sessions=None):
        """running | starting | stopped | crashed"""
        if self.up(sessions):
            return "running" if self.listening(0.5) else "starting"
        code = self.last_exit()
        if self.inst.desired == "running" and code not in (0, None):
            return "crashed"
        return "stopped"

    def java_flags(self):
        inst = self.inst
        flags = loaders.gc_flags(inst.ram_gb, inst.gc, inst.java_major, inst.compact_headers)
        return [*flags, "--enable-native-access=ALL-UNNAMED", *loaders.launch_args(inst)]

    def launch_argv(self, java):
        return [*platform.keep_awake_prefix(), str(java), *self.java_flags()]

    def pane_processes(self):
        """Every process running in this server's tmux pane (the shell, caffeinate, java and anything they started), as psutil objects.
        Empty for a Docker server and when there is no session."""
        if self.docker:
            return []
        import psutil
        out = tmux("list-panes", "-t", f"={self.session}:", "-F", "#{pane_pid}", capture=True).stdout.split()
        procs = []
        for pid in out:
            try:
                root = psutil.Process(int(pid))
                procs += [root, *root.children(recursive=True)]
            except (psutil.Error, ValueError):
                continue
        return procs

    def java_pid(self):
        m = self.mcserve_run()
        if m is not None:                       # mcserve's native process (its container's lives in another PID namespace)
            return m.get("pid") if m.get("runtime") != "docker" else None
        if self.docker:
            return None  # the process lives in the container's own PID namespace; see resources.py
        if platform.IS_WIN:
            from . import winrunner
            return winrunner.java_pid(self)
        out = tmux("list-panes", "-t", f"={self.session}:", "-F", "#{pane_pid}", capture=True).stdout.split()
        if not out:
            return self.stray()
        import psutil
        try:
            root = psutil.Process(int(out[0]))
            for p in [root, *root.children(recursive=True)]:
                if p.name().startswith("java"):
                    return p.pid
        except psutil.Error:
            return None
        return None

    # ----- RCON -----
    def rcon_port_for(self, used_ports=()):
        """The RCON port ensure_rcon sets: the one this server has, unless it has none or that one belongs to another server."""
        port = self.inst.rcon_port or int(self.prop("rcon.port", "0") or 0)
        if not port or port == 25575 and self.port != 25565 or port in used_ports:
            port = self.port + 10
            while port in used_ports:
                port += 1
        return port

    def ensure_rcon(self, used_ports=()):
        """Make sure RCON is enabled with a strong password on a free port."""
        p = self.props()
        port = self.rcon_port_for(used_ports)
        if p.get("enable-rcon") != "true":
            self.set_prop("enable-rcon", "true")
        if len(p.get("rcon.password", "")) < 20:
            self.set_prop("rcon.password", secrets.token_urlsafe(24))
        if p.get("rcon.port") != str(port):
            self.set_prop("rcon.port", port)
        if p.get("broadcast-rcon-to-ops") != "false":
            self.set_prop("broadcast-rcon-to-ops", "false")
        if self.inst.rcon_port != port:
            self.update(rcon_port=port)

    def rcon(self):
        p = self.props()
        if p.get("enable-rcon") != "true" or not p.get("rcon.password"):
            return None
        key = (self.name, int(p.get("rcon.port", 25575)), p["rcon.password"])
        with _rcon_lock:
            client = _rcon_clients.get(key)
            if client is None:
                client = _rcon_clients[key] = Rcon("127.0.0.1", key[1], key[2])
            return client

    # ----- console -----
    @property
    def log_path(self):
        return self.dir / "logs" / "latest.log"

    def log_size(self):
        return self.log_path.stat().st_size if self.log_path.exists() else 0

    def send(self, command):
        """Type a command into the server console (no reply)."""
        if self.mcserve_run() is not None:          # mcserve holds that console: mc has no session or container to type into
            die(f"Couldn't reach '{self.name}': it runs under mcserve and RCON doesn't answer. Use the mcserve portal.")
        if self.docker:
            from . import container as dk
            dk.send_stdin(self.container, command)
            return
        if platform.IS_WIN:
            from . import winrunner
            winrunner.send_command(self, command)
            return
        where = self.elsewhere()
        if where:
            die(f"{where} mc can't type into it from here, and RCON doesn't answer.")
        tmux("send-keys", "-t", f"={self.session}:", "-l", command)
        tmux("send-keys", "-t", f"={self.session}:", "Enter")

    def run(self, command, wait=1.5, timeout=None):
        """Run a console command and return its reply text. `timeout` (seconds) is how long RCON may take to answer: a slow
        command such as `save-all flush` on a big world asks for more than the default."""
        client = self.rcon()
        if client and (self.up() or self.accepting()):
            try:
                # Minecraft shares one RCON output buffer between connections, so commands from
                # different mc processes must take turns or their replies get mixed together.
                self.state_dir.mkdir(exist_ok=True)
                with open(self.state_dir / "rcon.lock", "w+", encoding="utf-8") as lock:
                    platform.lock_fd(lock.fileno(), blocking=True)
                    try:
                        return client.command(command, timeout)
                    finally:
                        with contextlib.suppress(OSError):
                            platform.unlock_fd(lock.fileno())
            except RconTimeout as e:
                if not is_idempotent(command):
                    # the server has the command and may run it: typing it into the console as well would run it twice
                    die(f"'{self.name}' did not answer in time ({e}). It was not sent again; look before you retry.")
                if os.environ.get("MC_DEBUG"):
                    print(f"[debug] RCON timed out for {command!r}: {e}; using console", flush=True)
            except RconError as e:
                if os.environ.get("MC_DEBUG"):
                    print(f"[debug] RCON failed for {command!r}: {e}; using console", flush=True)
                # RCON not up yet (still starting): fall back to the console
        if is_idempotent(command) and not command.lstrip().lower().startswith("save-") and self.mcserve_run() is not None:
            return ""       # a question, and only RCON reaches a world mcserve runs: no answer. (Anything else is refused by send.)
        start = self.log_size()
        self.send(command)
        time.sleep(wait)
        if not self.log_path.exists():
            return ""
        with open(self.log_path, "rb") as f:
            f.seek(start)
            lines = f.read().decode(errors="replace").strip().splitlines()
        return "\n".join(strip_log_prefix(ln) for ln in lines)

    def run_and_show(self, command, wait=1.5):
        reply = self.run(command, wait)
        for line in reply.splitlines() or ["(no reply)"]:
            info(line)
        return reply

    def require_up(self):
        if not self.accepting():
            die(f"Server '{self.name}' is not running. Start it: mc -s {self.name} start")

    def require_stopped(self, action):
        self.refuse_if_mcserve()
        forget_java()
        where = self.elsewhere()
        if where:
            die(f"{where} Stop it before you {action}: mc -s {self.name} stop")
        if self.up():
            die(f"Stop '{self.name}' before you {action}: mc -s {self.name} stop")
        self.refuse_if_docker_is_silent()
        self.refuse_if_port_answers()

    def refuse_if_port_answers(self):
        """A second guard for anything that changes a world's files: whatever answers on its port may be this world, started in a
        way mc can't see."""
        if not port_open("127.0.0.1", self.port, 0.5):
            return
        if any(o.name != self.name and o.port == self.port and o.up() for o in all_servers()):
            return                                      # another of mc's worlds holds that port, so it isn't this one
        die(f"Port {self.port} is answering, so '{self.name}' may be running where mc can't see it. Nothing was changed; "
            "stop whatever uses that port, then try again.")

    def refuse_if_docker_is_silent(self):
        """up() says False when Docker doesn't reply. That is good enough for a status line, not for touching the world's files.
        Asked about mc's own container and about the one an mcserve marker names (which reads as stale then)."""
        from . import container as dk
        names = [self.container] if self.docker else []
        marker = self._mcserve_marker()
        if marker.get("runtime") == "docker" and isinstance(marker.get("container"), str) and marker["container"]:
            names.append(marker["container"])
        if any(dk.unanswered(n) for n in names):
            die(f"Docker isn't answering, so mc can't tell whether '{self.name}' is stopped. Nothing was changed; "
                "try again when Docker Desktop responds.")

    # ----- paths -----
    @property
    def loader_info(self):
        return loaders.get(self.inst.loader)

    @property
    def mods_dir(self):
        """Where add-ons live: mods/ (Fabric, Quilt, Forge, NeoForge) or plugins/ (Paper)."""
        return self.dir / (self.loader_info.content or "mods")

    @property
    def world_name(self):
        return self.prop("level-name") or "world"

    @property
    def world_dir(self):
        return self.dir / self.world_name

    def world_dirs(self):
        """Every folder that is part of the world on disk (Paper keeps the Nether and End in sibling folders)."""
        dirs = [self.world_dir]
        if self.loader_info.separate_dimensions:
            dirs += [self.dir / f"{self.world_name}{suffix}" for suffix in ("_nether", "_the_end")]
        return [d for d in dirs if d.exists()]

    @property
    def backups_dir(self):
        return BACKUPS / self.name

    def json_list(self, file):
        p = self.dir / file
        try:
            return json.loads(p.read_text(encoding="utf-8", errors="replace")) if p.exists() else []
        except ValueError:
            return []

    def has_mod(self, prefix):
        return self.mods_dir.exists() and any(self.mods_dir.glob(f"{prefix}*.jar"))


def dk_tail(s, lines=30):
    """Last lines of a Docker-runtime server's output, to show before attaching to its console."""
    from . import container
    r = container.docker("logs", "--tail", str(lines), s.container)
    return (r.stdout + r.stderr).rstrip()


def all_servers():
    if not SERVERS.exists():
        return []
    return [Server(p.name) for p in sorted(SERVERS.iterdir()) if (p / "instance.json").exists()]


def get_server(name):
    s = Server(name)
    if not s.cfg_path.exists():
        names = ", ".join(x.name for x in all_servers()) or "none yet"
        die(f"No server named '{name}'. Servers: {names}")
    return s


def default_server_name():
    servers = all_servers()
    chosen = setting("default")
    if chosen and any(s.name == chosen for s in servers):
        return chosen
    if len(servers) == 1:
        return servers[0].name
    return None


def used_ports(exclude=None):
    """Game and RCON ports claimed by servers (other than `exclude`)."""
    ports = set()
    for s in all_servers():
        if s.name == exclude:
            continue
        ports.add(s.port)
        rp = s.inst.rcon_port or s.prop("rcon.port")
        if rp:
            ports.add(int(rp))
    return ports


def free_port(start=25565, extra=()):
    taken = used_ports() | set(extra)
    port = start
    while port in taken or port + 10 in taken or port_open("127.0.0.1", port, 0.3):
        port += 1
    return port
