"""Friends on my Wi-Fi: one switch per world, off by default.

The world and its console (RCON) stay on 127.0.0.1. A small relay opens only the game port (TCP), and the voice chat port (UDP),
on this Mac's Wi-Fi address and passes what arrives to the loopback. Switching it off ends the relay process, which closes the
door at once, with no restart of the world.

It stays open only while all of this is true, checked again every couple of seconds by the relay itself:
  the switch is on, the whitelist is on, the share mode isn't hidden, the world runs and listens on this Mac only, and the Wi-Fi
  address hasn't changed.
The agent (and a start) opens it again when all of it is true once more.

Because of the relay every player on the Wi-Fi reaches the server from this Mac's address: banning by address can't work there.

State lives in the world's own .mc folder: wifi.json (the switch) and relay.json (the running relay). A copy of a world
(mc clone) doesn't get either.
"""
import asyncio
import contextlib
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import events, platform, share, voice
from . import container as dk
from .atomic import write_json_atomic
from .core import ROOT, Fail, die, file_lock, get_server, info

LOOPBACK = "127.0.0.1"
CHECK_EVERY = 2.0               # how often the relay looks whether it should still be open
UNSURE_LIMIT = 2                # checks in a row that may fail to tell how the world listens before the relay closes
MAX_TCP, MAX_PER_SOURCE = 100, 16
MAX_UDP, UDP_IDLE = 64, 120
SPAWN_WAIT = 5.0
NO_IP_BANS = ("Players who join over the Wi-Fi all reach the server from this Mac's address, so banning by address doesn't work "
              "for them. Ban by name and keep the whitelist on.")


# ---------- the switch ----------
def _file(s, name):
    return s.state_dir / name


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def setting(s):
    """'on', 'off' (switched off on purpose: the world stays on this Mac only), or '' (never used: the share mode decides)."""
    value = _read(_file(s, "wifi.json")).get("friends")
    return value if value in ("on", "off") else ""


def _save(s, value):
    s.state_dir.mkdir(exist_ok=True)
    write_json_atomic(_file(s, "wifi.json"), {"friends": value})


def _lock(s):
    """One opening or closing at a time (the agent, a start and a person can all ask at once)."""
    s.state_dir.mkdir(exist_ok=True)
    return file_lock(s.state_dir / "wifi.lock", "changing Friends on my Wi-Fi", wait=15, label=f"'{s.name}'")


# ---------- when it may be open ----------
def _remembers_logins(s):
    """Would EasyAuth let a name back in without its password, only because it comes from the same address as before? Behind
    the relay every player has the same address. A config that can't be read counts as yes: remembering is its default."""
    if s.prop("online-mode") != "false" or not s.has_mod("easyauth"):
        return False
    try:
        text = (s.dir / "config" / "EasyAuth" / "main.conf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    seconds = re.findall(r"(?m)^[ \t]*session-timeout[ \t]*[=:][ \t]*(-?\d+)", text)
    return not seconds or int(seconds[-1]) > 0


def blocked(s):
    """(code, sentence) when the door must stay shut whatever the switch says, else None."""
    if share.mode() == "hidden":
        return "hidden_mode", ("The share mode is hidden, so friends join only through the internet address. "
                               "Change it first with: mc share mode local")
    if not (s.dir / "server.properties").exists():
        return "never_started", "Start this world once first, so that its settings exist."
    if s.prop("white-list") != "true":
        return "whitelist_off", "Turn the whitelist on first. Without it anyone on the Wi-Fi could join."
    if _remembers_logins(s):
        return "logins_remembered", ("This world's login mod lets a player back in without a password from the same address, "
                                     "and everyone on the Wi-Fi arrives from the same one. Set session-timeout=-1 in "
                                     "config/EasyAuth/main.conf, restart the world, then try again.")
    return None


def lan_address():
    """This Mac's Wi-Fi address when it is an ordinary home or office address (never loopback or a public one), else None."""
    ip = platform.lan_ip()
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if a.version != 4 or not a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified:
        return None
    return ip


def _is_loopback(host):
    try:
        a = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    return (getattr(a, "ipv4_mapped", None) or a).is_loopback


def _listeners(pid):
    """[(host, port)] of the TCP sockets process `pid` listens on, and [(host, port)] of its UDP sockets."""
    import psutil
    proc = psutil.Process(pid)
    get = getattr(proc, "net_connections", None) or proc.connections
    tcp, udp = [], []
    for c in get(kind="inet"):
        if not c.laddr:
            continue
        if c.type == socket.SOCK_DGRAM:
            udp.append((c.laddr.ip, c.laddr.port))
        elif c.status == psutil.CONN_LISTEN:
            tcp.append((c.laddr.ip, c.laddr.port))
    return tcp, udp


def local_only(s):
    """Does the running world listen on this Mac only (its game port and its console)? True, False, or None when it can't be told
    (not listening yet, or nobody may look). The relay opens only on True."""
    ports = {s.port}
    rcon = s.inst.rcon_port or int(s.prop("rcon.port", "0") or 0)
    if rcon:
        ports.add(rcon)
    m = s.mcserve_run()
    container = m.get("container") if m and m.get("runtime") == "docker" else s.container if s.docker and m is None else None
    if container:
        published = ((dk.inspect(container) or {}).get("NetworkSettings") or {}).get("Ports") or {}
        if not published.get(f"{s.port}/tcp"):
            return None
        return all(_is_loopback(b.get("HostIp")) for p in ports for b in published.get(f"{p}/tcp") or [])
    pid = s.java_pid()
    if not pid:
        return None
    try:
        tcp, _ = _listeners(pid)
    except Exception:                                    # noqa: BLE001 - gone, or not ours to inspect: can't tell
        return None
    if not any(port == s.port for _, port in tcp):
        return None
    return all(_is_loopback(host) for host, port in tcp if port in ports)


def voice_port(s):
    """The UDP port to relay for Simple Voice Chat, or None (not installed, or it shares nothing to relay)."""
    try:
        if not voice.installed(s):
            return None
        port = voice.udp_port(s)
    except Exception:                                    # noqa: BLE001 - voice chat must never keep the game port shut
        return None
    return port if 1024 <= port <= 65535 else None


def voice_already_open(s, port):
    """True when the voice chat mod listens on more than this Mac by its own settings (then there is nothing to relay)."""
    pid = None if s.docker else s.java_pid()
    if not pid:
        return False
    try:
        _, udp = _listeners(pid)
    except Exception:                                    # noqa: BLE001
        return False
    return any(p == port and not _is_loopback(host) for host, p in udp)


# ---------- the running relay ----------
def _is_relay(pid, name):
    """Is this pid alive and really this world's relay? (A reused pid is never killed or trusted.)"""
    try:
        import psutil
        p = psutil.Process(int(pid))
        line = p.cmdline()
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE and "mcctl.relay" in line and name in line
    except Exception:                                    # noqa: BLE001 - gone, or not ours to inspect
        return False


def state(s):
    """{pid, ip, port, udp} of the relay that is open right now, else {}."""
    st = _read(_file(s, "relay.json"))
    return st if st.get("pid") and _is_relay(st["pid"], s.name) else {}


def running(s):
    """Is the door open? Cached for 2 s: the dashboard asks every second."""
    return platform._cached(f"relay:{s.name}", 2, lambda: bool(state(s)))


def _forget(s):
    platform._ttl_cache.pop(f"relay:{s.name}", None)


def close(s):
    """End this world's relay, if there is one. Returns True when something was closed."""
    st = _read(_file(s, "relay.json"))
    closed = False
    pid = st.get("pid")
    if pid and _is_relay(pid, s.name):
        import psutil
        with contextlib.suppress(psutil.Error, OSError):
            p = psutil.Process(int(pid))
            p.terminate()
            try:
                p.wait(timeout=3)
            except psutil.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
        closed = True
    with contextlib.suppress(OSError):
        _file(s, "relay.json").unlink()
    _forget(s)
    if closed:
        events.add(s.name, "info", "Friends on my Wi-Fi: closed")
    return closed


def spawn(s, ip, port, udp):
    """Start the relay as its own process and wait until it says it is listening. Returns True when it is."""
    if os.environ.get("MC_NO_RELAY"):                    # tests: never open a port on a network
        return False
    package = Path(__file__).resolve().parent.parent
    proc = subprocess.Popen([sys.executable, "-m", "mcctl.relay", s.name, ip, str(port), str(udp or 0)], cwd=package,
                            env={**os.environ, "MC_HOME": str(ROOT)}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + SPAWN_WAIT
    while time.monotonic() < deadline:
        if _read(_file(s, "relay.json")).get("pid") == proc.pid:
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.1)
    proc.terminate()
    return False


def ensure(s):
    """Open, keep or close the relay as things stand. Called when the switch changes, after a start, and by the agent every pass.
    Returns a sentence when it changed something, else None."""
    if not setting(s) and not _file(s, "relay.json").exists():
        return None                                      # never used: nothing to look at
    with _lock(s):
        return _ensure(s)


def _ensure(s):
    want = setting(s) == "on" and blocked(s) is None and s.up() and local_only(s) is True
    ip = lan_address() if want else None
    if not ip:
        return "Friends on my Wi-Fi: closed" if close(s) else None
    port, udp = s.port, voice_port(s)
    if udp and voice_already_open(s, udp):
        udp = None
    st = state(s)
    if st and (st.get("ip"), st.get("port"), st.get("udp")) == (ip, port, udp):
        return None
    close(s)
    opened = spawn(s, ip, port, udp)
    _forget(s)
    if not opened:
        return "Friends on my Wi-Fi: couldn't open the port (something else may be using it)"
    events.add(s.name, "info", "Friends on my Wi-Fi: open")
    return "Friends on my Wi-Fi: open"


def ensure_quietly(s):
    """ensure() for places where a problem here must not stop the real work (starting a world)."""
    try:
        said = ensure(s)
        if said:
            info(f"  {said}")
    except Exception as e:                               # noqa: BLE001
        info(f"  Friends on my Wi-Fi couldn't be opened: {e}")


# ---------- switching ----------
def turn_on(s):
    """Switch Friends on my Wi-Fi on for one world. Refused while the whitelist is off or the share mode is hidden."""
    s.refuse_if_mcserve()
    why = blocked(s)
    if why:
        die(why[1])
    if platform.IS_WIN:
        die("Friends on my Wi-Fi isn't available on Windows.")
    with s.op_lock("opening it to the Wi-Fi"):
        s.refuse_if_mcserve()
        _save(s, "on")
        if not s.docker and s.prop("server-ip") != LOOPBACK:
            s.set_prop("server-ip", LOOPBACK)            # the world and its console on this Mac only, from its next start on
    ensure(s)
    return status(s)


def turn_off(s):
    """Close it. Always allowed, immediate, and the world stays on this Mac only from its next start on."""
    with _lock(s):
        _save(s, "off")
        close(s)
    if not s.docker and s.mcserve_run() is None and (s.dir / "server.properties").exists() and s.prop("server-ip") != LOOPBACK:
        s.set_prop("server-ip", LOOPBACK)
    events.add(s.name, "info", "Friends on my Wi-Fi: switched off")
    return status(s)


def status(s):
    """Everything a screen needs about one world's switch. `address` is what to give friends, only while the door is open."""
    from . import network                                # imports this module
    on = setting(s)
    opened = bool(state(s))
    why = blocked(s)
    up = s.up()
    here_only = local_only(s) if up else None
    mac = None
    if s.mcserve_run() is not None:
        mac = ("owned_by_mcserve", "This world is run by mc serv, so mc doesn't change it. Stop it there first.")
    cant = mac or why
    address = network.display_address(s).get("wifi") if opened else None
    udp = voice_port(s)
    out = {"world": s.name, "friends": on or "default", "open": opened, "address": address, "share_mode": share.mode(),
           "running": up, "whitelist": s.prop("white-list") == "true",
           "can_turn_on": cant is None, "why_not_code": cant[0] if cant else None, "why_not": cant[1] if cant else None,
           # the world itself listens beyond this Mac (its console too): nothing the relay can close without a restart
           "world_open_to_wifi": here_only is False, "needs_restart": on != "" and here_only is False,
           "voice": {"port": udp, "relayed": bool(opened and state(s).get("voice"))} if udp else None,
           "mac_vpn": platform.vpn_active(), "note": NO_IP_BANS}
    warnings = out["warnings"] = []
    if s.prop("online-mode") == "false" and not s.has_mod("easyauth"):
        warnings.append("This world accepts unpaid accounts and has no login mod, so anyone on the Wi-Fi who knows a "
                        "whitelisted name could join as that player.")
    if s.has_mod("Geyser") or s.has_mod("geyser"):
        warnings.append("Bedrock players (Geyser) use a port of their own, which this switch doesn't open or close.")
    return out


# ---------- the relay process ----------
def _allowed_peer(host):
    """Only neighbours: private, link-local or loopback source addresses (never somebody from the open internet)."""
    try:
        a = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    a = getattr(a, "ipv4_mapped", None) or a
    return a.is_private or a.is_link_local or a.is_loopback


async def _pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class _UdpBack(asyncio.DatagramProtocol):
    """The loopback side of one player's voice: what the server answers goes back to that player."""

    def __init__(self, front, peer):
        self.front, self.peer = front, peer
        self.transport, self.waiting, self.last = None, [], time.monotonic()

    def connection_made(self, transport):
        self.transport = transport
        for data in self.waiting:
            transport.sendto(data)
        self.waiting = []

    def send(self, data):
        self.last = time.monotonic()
        if self.transport:
            self.transport.sendto(data)
        elif len(self.waiting) < 16:
            self.waiting.append(data)

    def datagram_received(self, data, addr):
        self.last = time.monotonic()
        self.front.transport.sendto(data, self.peer)

    def error_received(self, exc):
        pass


class _UdpFront(asyncio.DatagramProtocol):
    def __init__(self, target_port):
        self.target, self.sessions, self.transport, self.tasks = target_port, {}, None, set()

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        session = self.sessions.get(addr)
        if session is None:
            self.expire()
            if len(self.sessions) >= MAX_UDP or not _allowed_peer(addr[0]):
                return
            session = self.sessions[addr] = _UdpBack(self, addr)
            loop = asyncio.get_running_loop()
            task = loop.create_task(loop.create_datagram_endpoint(lambda s=session: s, remote_addr=(LOOPBACK, self.target)))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        session.send(data)

    def expire(self):
        now = time.monotonic()
        for addr, session in list(self.sessions.items()):
            if now - session.last > UDP_IDLE:
                if session.transport:
                    session.transport.close()
                del self.sessions[addr]

    def close(self):
        for session in self.sessions.values():
            if session.transport:
                session.transport.close()
        self.sessions.clear()
        if self.transport:
            self.transport.close()


class Relay:
    """Forward listen_ip:port (TCP), and listen_ip:udp when given, to the same service on 127.0.0.1."""

    def __init__(self, listen_ip, port, target_port=None, udp=None, udp_target=None):
        self.ip, self.port, self.target = listen_ip, port, target_port or port
        self.udp, self.udp_target = udp, udp_target or udp
        self.server, self.udp_front = None, None
        self.writers, self.per_source = set(), {}

    async def start(self):
        self.server = await asyncio.start_server(self._handle, self.ip, self.port, reuse_address=True)
        self.port = self.server.sockets[0].getsockname()[1]
        if self.udp is not None:
            try:
                transport, self.udp_front = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: _UdpFront(self.udp_target), local_addr=(self.ip, self.udp))
                self.udp = transport.get_extra_info("sockname")[1]
            except OSError:
                self.udp = None                      # a busy voice port must not keep the game shut

    async def _handle(self, reader, writer):
        host = (writer.get_extra_info("peername") or ("",))[0]
        if (not _allowed_peer(host) or len(self.writers) >= 2 * MAX_TCP or self.per_source.get(host, 0) >= MAX_PER_SOURCE):
            writer.close()
            return
        self.per_source[host] = self.per_source.get(host, 0) + 1
        mine = [writer]
        self.writers.add(writer)
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(LOOPBACK, self.target), 5)
            mine.append(up_writer)
            self.writers.add(up_writer)
            await asyncio.gather(_pump(reader, up_writer), _pump(up_reader, writer))
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            for w in mine:
                self.writers.discard(w)
                with contextlib.suppress(Exception):
                    w.close()
            self.per_source[host] -= 1
            if not self.per_source[host]:
                del self.per_source[host]

    def close(self):
        """Shut the door and drop everyone who came through it."""
        if self.server:
            self.server.close()
        for w in list(self.writers):
            with contextlib.suppress(Exception):
                w.transport.abort()
        if self.udp_front:
            self.udp_front.close()


def still_wanted(s, ip, port, unsure):
    """(keep it open?, how many checks in a row could not tell how the world listens)."""
    if setting(s) != "on" or blocked(s) or not s.up() or s.port != port or lan_address() != ip:
        return False, 0
    here_only = local_only(s)
    if here_only is None:
        return unsure < UNSURE_LIMIT, unsure + 1
    return here_only, 0


async def serve(name, ip, port, udp):
    s = get_server(name)
    relay = Relay(ip, port, udp=udp)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, stop.set)
    await relay.start()
    s.state_dir.mkdir(exist_ok=True)
    write_json_atomic(_file(s, "relay.json"), {"pid": os.getpid(), "ip": ip, "port": port, "udp": udp,
                                               "voice": relay.udp is not None, "at": time.time()})
    unsure = 0
    try:
        while not stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), CHECK_EVERY)
            if stop.is_set():
                break
            platform._ttl_cache.pop("lan_ip", None)
            keep, unsure = still_wanted(s, ip, port, unsure)
            if not keep:
                events.add(s.name, "info", "Friends on my Wi-Fi: closed")
                break
    finally:
        relay.close()
        if _read(_file(s, "relay.json")).get("pid") == os.getpid():
            with contextlib.suppress(OSError):
                _file(s, "relay.json").unlink()


def main(argv):
    name, ip, port, udp = argv[0], argv[1], int(argv[2]), int(argv[3])
    s = get_server(name)
    if ip != lan_address() or setting(s) != "on" or blocked(s):    # nothing but the switch can make this open anything
        raise Fail("Friends on my Wi-Fi isn't switched on for this world.")
    asyncio.run(serve(name, ip, port, udp or None))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (Fail, OSError, ValueError, IndexError):
        sys.exit(1)
