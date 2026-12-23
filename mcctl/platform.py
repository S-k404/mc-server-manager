"""Everything OS-specific lives here, so mcctl runs on macOS, Linux, and Windows 11."""
import ctypes
import functools
import os
import platform as _platform
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
IS_WIN = sys.platform == "win32"


def enable_vt_console():
    """Enable UTF-8 streams and VT100 escape sequences on Windows 11 consoles."""
    if not IS_WIN:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleOutputCP(65001)
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except (OSError, AttributeError):
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, AttributeError, ValueError):
            pass


# Windows byte-range locks are mandatory (nobody else may even read a locked byte), so mc locks one byte far past anything it writes
# in a lock file: the note saying who holds it stays readable.
WIN_LOCK_BYTE = 1 << 30


def lock_path(path, root):
    """Where the lock file for `path` really lives. On macOS and Linux that is `path` itself. Windows can't rename a folder while a
    file in it is open, and `mc delete` and `mc rename` move a server's folder while holding its lock, so there it is kept in
    `root`/.mc-locks instead."""
    path = Path(path)
    if not IS_WIN:
        return path
    name = os.path.normcase(os.path.relpath(path, root)).replace("\\", "/").replace("/", "__")
    return Path(root) / ".mc-locks" / name


def _windows_lock(fd, mode):
    """msvcrt locks from the file position: lock at WIN_LOCK_BYTE, then put the position back at the start, where callers write."""
    os.lseek(fd, WIN_LOCK_BYTE, os.SEEK_SET)
    try:
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, 0, os.SEEK_SET)


def lock_fd(fd, blocking=False):
    """Acquire an exclusive lock on file descriptor `fd`. Held by someone else: `blocking` waits for it, otherwise OSError."""
    if fcntl is not None:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(fd, flags)
        return
    while msvcrt is not None:
        try:
            return _windows_lock(fd, msvcrt.LK_NBLCK)
        except PermissionError:              # held. msvcrt's own blocking mode (LK_LOCK) gives up after ten tries a second apart
            if not blocking:
                raise
            time.sleep(0.05)


def unlock_fd(fd):
    """Release an exclusive lock on file descriptor `fd`."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    if msvcrt is not None:
        _windows_lock(fd, msvcrt.LK_UNLCK)


def make_private(path):
    """Close `path`, a file holding a secret, to other users. macOS and Linux: mode 600. Windows ignores that mode (chmod there
    only sets read-only), so the file gets an access list that names this user and inherits nothing from its folder, so a
    group like Users or Everyone on the folder does not reach it. SYSTEM and Administrators keep the access they had.
    Returns False if Windows would not do it."""
    if not IS_WIN:
        os.chmod(path, 0o600)
        return True
    sid = _windows_sid()
    if not sid:
        return False
    try:
        argv = [_system32("icacls.exe"), str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"]
        return subprocess.run(argv, capture_output=True).returncode == 0
    except OSError:
        return False


@functools.cache
def _windows_sid():
    try:
        out = subprocess.run([_system32("whoami.exe"), "/user", "/fo", "csv", "/nh"], capture_output=True).stdout
    except OSError:
        return None
    found = re.search(rb"S-1-[0-9-]+", out)
    return found.group(0).decode() if found else None


def windows_account():
    """The account this process runs as, `DOMAIN\\user`, or None. Asked of Windows rather than read from USERNAME and USERDOMAIN,
    which a launcher that starts a process as another user can leave as they were for the first. Not read from `whoami`: it prints
    in the console's code page, which turns an accented name into something else."""
    try:
        import ctypes
        size = ctypes.c_ulong(512)
        name = ctypes.create_unicode_buffer(size.value)
        if ctypes.windll.secur32.GetUserNameExW(2, name, ctypes.byref(size)):          # 2 = NameSamCompatible: DOMAIN\user
            return name.value or None
    except (AttributeError, OSError):                                                  # not Windows
        pass
    return None


def _system32(name):
    """Windows' own tool, not whatever has the same name on PATH (Git for Windows ships another whoami)."""
    return os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", name)


def tail_file(path, lines=40, follow=False):
    """Cross-platform fallback for `tail -n <lines> [-f]` when /usr/bin/tail is unavailable."""
    from collections import deque

    p = Path(path)
    with p.open("r", encoding="utf-8", errors="replace") as f:
        recent = deque(f, maxlen=max(0, lines))
        for line in recent:
            sys.stdout.write(line)
        sys.stdout.flush()
        if not follow:
            return
        try:
            while True:
                chunk = f.read()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                else:
                    time.sleep(0.25)
        except KeyboardInterrupt:
            pass

_libc = None
_clonefile_func = None
if IS_MAC:
    try:
        _libc = ctypes.CDLL(None, use_errno=True)
        if hasattr(_libc, "clonefile"):
            _clonefile_func = _libc.clonefile
            _clonefile_func.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
            _clonefile_func.restype = ctypes.c_int
    except Exception:
        _clonefile_func = None


def clone_file(src, dst):
    """Copy a file using copy-on-write cloning on macOS APFS (clonefile(2)). Falls back to shutil.copy2."""
    src_path = os.fspath(src)
    dst_path = os.fspath(dst)
    if os.path.isdir(dst_path):
        dst_path = os.path.join(dst_path, os.path.basename(src_path))
    if _clonefile_func is not None:
        if os.path.lexists(dst_path):
            try:
                os.unlink(dst_path)
            except OSError:
                pass
        try:
            res = _clonefile_func(os.fsencode(src_path), os.fsencode(dst_path), 0)
            if res == 0:
                return dst_path
        except (OSError, ValueError):
            pass
    return shutil.copy2(src, dst)


def clone_tree(src, dst, symlinks=False, ignore=None, copy_function=None, ignore_dangling_symlinks=False, dirs_exist_ok=False):
    """Copy a directory tree using copy-on-write cloning on macOS APFS.
    Without an ignore filter and when destination does not exist, uses clonefile(2) to clone
    the entire directory tree instantly in one syscall.
    With an ignore filter, delegates to shutil.copytree using clone_file for each file."""
    src_path = os.fspath(src)
    dst_path = os.fspath(dst)
    if _clonefile_func is not None and ignore is None and not dirs_exist_ok and not os.path.exists(dst_path):
        try:
            res = _clonefile_func(os.fsencode(src_path), os.fsencode(dst_path), 0)
            if res == 0:
                return dst_path
        except (OSError, ValueError):
            pass
    cf = copy_function or (clone_file if _clonefile_func is not None else shutil.copy2)
    return shutil.copytree(src, dst, symlinks=symlinks, ignore=ignore, copy_function=cf,
                           ignore_dangling_symlinks=ignore_dangling_symlinks, dirs_exist_ok=dirs_exist_ok)


def keep_awake_prefix():
    """Command prefix that stops the machine sleeping while a server runs."""
    if IS_MAC and shutil.which("caffeinate"):
        return ["caffeinate", "-i", "-s"]
    return []


_ttl_cache = {}


def _cached(key, ttl, fn):
    """fn()'s result, reused for `ttl` seconds. These answers change rarely but used to cost a subprocess every second."""
    now = time.monotonic()
    hit = _ttl_cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = fn()
    _ttl_cache[key] = (now, value)
    return value


def lan_ip():
    """This machine's address on the local network (not the VPN tunnel). Cached for 30 s."""
    return _cached("lan_ip", 30, _lan_ip)


def _lan_ip():
    if IS_MAC:
        for iface in ("en0", "en1"):
            out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True).stdout.strip()
            if out:
                return out
    for name, addrs in psutil.net_if_addrs().items():
        if name.startswith(("lo", "utun", "tun", "wg", "docker", "br-", "veth")):
            continue
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                return a.address
    return "unknown"


def vpn_active():
    """True when the default route goes through a tunnel interface (VPN). Cached for 3 s."""
    return _cached("vpn_active", 3, _vpn_active)


def _vpn_active():
    if IS_MAC:
        out = subprocess.run(["netstat", "-rn", "-f", "inet"], capture_output=True, text=True).stdout
        defaults = [ln.split()[-1] for ln in out.splitlines() if ln.startswith("default")]
        return bool(defaults) and defaults[0].startswith("utun")
    if IS_WIN:
        try:
            stats = psutil.net_if_stats()
        except OSError:
            return False
        for name, st in stats.items():
            low = name.lower()
            if st.isup and any(tok in low for tok in ("proton", "wireguard", "wintun", "tun", "wg")):
                return True
        return False
    try:
        out = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True).stdout
    except OSError:
        return False                                  # no `ip` (a minimal Linux image): can't tell, so assume no tunnel
    return any(t in out for t in ("dev tun", "dev wg"))


def proton_allows_lan():
    """True/False for ProtonVPN's own "Allow LAN connections" setting, None if it can't be read.

    Read-only: mc never changes another app's settings, routes or firewall. With the setting off, Proton's tunnel
    captures local-network traffic and friends on the same Wi-Fi can't reach this machine.
    """
    if not IS_MAC:
        return None
    import plistlib
    try:   # `defaults export` reads through macOS's preferences daemon (the plist file itself isn't current)
        out = subprocess.run(["defaults", "export", "ch.protonvpn.mac", "-"], capture_output=True, timeout=10)
        prefs = plistlib.loads(out.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    for key, value in prefs.items():
        if key.startswith("excludeLocalNetworks"):
            text = (value.decode(errors="replace") if isinstance(value, bytes) else str(value)).strip('" ').lower()
            return text in ("on", "true", "1", "yes")
    return None


def power_notes():
    """Plain sentences about why this Mac may run a server slower than it could: Low Power Mode, a CPU that macOS has slowed because
    it is hot, being on battery. [] on other systems, when nothing is wrong and when an answer can't be read. Read-only: mc never
    changes the Mac's settings (it only says where to). Cached for 30 s."""
    return _cached("power_notes", 30, _power_notes)


def _mac_text(*cmd):
    """A Mac command's output, '' if it is missing, fails or hangs."""
    try:
        return subprocess.run(list(cmd), capture_output=True, text=True, timeout=5).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _power_notes():
    if not IS_MAC:
        return []
    notes = []
    try:
        modes = dict(re.findall(r"^\s*(lowpowermode|powermode)\s+(\d+)", _mac_text("pmset", "-g"), re.M))
        if modes.get("lowpowermode") == "1" or modes.get("powermode") == "1":     # powermode: 0 automatic, 1 low, 2 high
            notes.append("Low Power Mode is on: macOS slows the CPU to save power, so chunks and game ticks take longer. "
                         "Turn it off in System Settings > Battery.")
        limit = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", _mac_text("pmset", "-g", "therm"))
        if limit and int(limit.group(1)) < 100:
            notes.append(f"macOS has slowed the CPU to {limit.group(1)}% of its speed because the Mac is hot. "
                         "Give it air and a hard surface, and it speeds up again.")
        battery = psutil.sensors_battery()
        if battery is not None and battery.power_plugged is False:
            notes.append("The Mac is on battery power: plug it in to keep a server at full speed.")
    except Exception:                                            # an odd answer must never stop `mc tune`
        pass
    return notes


def copy_to_clipboard(text):
    tools = (["clip"],) if IS_WIN else (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"])
    for tool in tools:
        if shutil.which(tool[0]):
            subprocess.run(tool, input=text, text=True)
            return True
    return False


def notify(title, message):
    """Desktop notification; silently does nothing where unsupported."""
    if IS_MAC:
        script = f'display notification {json_str(message)} with title {json_str(title)}'
        subprocess.run(["osascript", "-e", script], capture_output=True)
    elif shutil.which("notify-send"):
        subprocess.run(["notify-send", title, message], capture_output=True)


def json_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def total_ram_gb():
    return psutil.virtual_memory().total // 2**30


def java_target():
    """(os, arch) names as used by the Adoptium API."""
    os_name = "mac" if IS_MAC else ("windows" if IS_WIN else "linux")
    machine = _platform.machine().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x64"
    return os_name, arch


def java_bins(runtime_dir):
    """All java binaries inside extracted JRE folders (macOS, Linux, or Windows layout)."""
    yield from Path(runtime_dir).glob("*/Contents/Home/bin/java")
    yield from Path(runtime_dir).glob("*/bin/java")
    yield from Path(runtime_dir).glob("*/bin/java.exe")


def tmux_path():
    if IS_WIN:
        return shutil.which("tmux") or "tmux"
    found = shutil.which("tmux")
    if found:
        return found
    if IS_MAC:
        for p in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/opt/local/bin/tmux"):
            if Path(p).is_file():
                return p
        return "/opt/homebrew/bin/tmux"
    return "/usr/bin/tmux"


def memory_pressure_free_percent():
    """macOS memory free percentage from `memory_pressure -Q`, None if unavailable. Cached for 5 s."""
    return _cached("memory_pressure", 5, _memory_pressure_free_percent)


def _memory_pressure_free_percent():
    if not IS_MAC:
        return None
    m = re.search(r"free percentage:\s*(\d+)%", _mac_text("memory_pressure", "-Q"))
    return int(m.group(1)) if m else None


def cpu_name():
    """CPU brand string, cached."""
    return _cached("cpu_name", 3600, _cpu_name)


def _cpu_name():
    if IS_MAC:
        name = _mac_text("sysctl", "-n", "machdep.cpu.brand_string").strip()
        if name:
            return name
    try:
        for line in open("/proc/cpuinfo", encoding="utf-8", errors="replace"):
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return _platform.processor() or _platform.machine()

