"""Friends on my Wi-Fi. Loopback only: nothing here ever opens a port on a network (conftest sets MC_NO_RELAY)."""
import asyncio
import json
import socket
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path

import pytest

from mcctl import agent, core, moderation, network, platform, relay, share
from mcctl.core import Fail

REPO = Path(__file__).resolve().parent.parent
LAN = "10.77.88.99"


@pytest.fixture
def world(make_server, monkeypatch):
    monkeypatch.setattr(platform, "lan_ip", lambda: LAN)
    monkeypatch.setattr(platform, "vpn_active", lambda: False)
    return make_server("alpha", props={"white-list": "true"})


@pytest.fixture
def fake_door(monkeypatch):
    """The world runs and listens on this Mac only, and the relay process is only remembered."""
    door = types.SimpleNamespace(open=None, opened=[], closed=0, up=True, local=True)

    def spawn(s, ip, port, udp):
        door.open = {"pid": 1, "ip": ip, "port": port, "udp": udp}
        door.opened.append((ip, port, udp))
        return True

    def close(s):
        was, door.open = door.open, None
        door.closed += bool(was)
        return bool(was)
    monkeypatch.setattr(platform, "IS_WIN", False)         # the switch itself is POSIX-only; test its rules everywhere
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: door.up)
    monkeypatch.setattr(relay, "local_only", lambda s: door.local)
    monkeypatch.setattr(relay, "spawn", spawn)
    monkeypatch.setattr(relay, "close", close)
    monkeypatch.setattr(relay, "state", lambda s: door.open or {})
    monkeypatch.setattr(relay, "running", lambda s: bool(door.open))
    monkeypatch.setattr(relay, "voice_port", lambda s: None)
    return door


# ---------- the switch ----------
def test_a_world_that_never_used_the_switch_is_left_exactly_as_before(world):
    assert relay.setting(world) == "" and relay.ensure(world) is None
    assert not world.state_dir.exists() or not (world.state_dir / "wifi.json").exists()
    for mode, bind, publish in ((None, None, ""), ("local", "", ""), ("hidden", "127.0.0.1", "127.0.0.1:")):
        core.save_setting("share_mode", mode)
        assert share.wanted_bind(world) == bind and share.publish_host(world) == publish
        assert share.wanted_bind() == bind and share.publish_host() == publish
    assert share.mode() == "hidden"


@pytest.mark.parametrize("props,mode,code", [({"white-list": "false"}, "local", "whitelist_off"), ({"white-list": ""}, "local", "whitelist_off"),
                                             ({"white-list": "true"}, "hidden", "hidden_mode")])
def test_it_stays_shut_without_a_whitelist_or_in_hidden_mode(make_server, props, mode, code):
    core.save_setting("share_mode", mode)
    s = make_server("shut", props=props)
    assert relay.blocked(s)[0] == code
    with pytest.raises(Fail):
        relay.turn_on(s)
    assert relay.setting(s) == "" and s.prop("server-ip") == ""


def test_turn_on_is_refused_on_windows(world, monkeypatch):
    monkeypatch.setattr(platform, "IS_WIN", True)
    with pytest.raises(Fail, match="Windows"):
        relay.turn_on(world)
    assert relay.setting(world) == ""


def test_switching_on_keeps_the_world_on_this_mac_and_opens_only_the_relay(world, fake_door):
    core.save_setting("share_mode", "local")
    st = relay.turn_on(world)
    assert st["friends"] == "on" and st["open"] and fake_door.opened == [(LAN, 25565, None)]
    assert world.prop("server-ip") == "127.0.0.1" and share.wanted_bind(world) == "127.0.0.1"
    assert share.publish_host(world) == "127.0.0.1:" and share.mode() == "local"      # the share mode is left alone
    share.apply_bind(world)
    assert world.prop("server-ip") == "127.0.0.1"                        # local mode no longer opens this world at a start
    assert relay.ensure(world) is None and len(fake_door.opened) == 1    # nothing to change the next time round
    st = relay.turn_off(world)
    assert st["friends"] == "off" and not st["open"] and fake_door.closed == 1
    assert share.wanted_bind(world) == "127.0.0.1" and world.prop("server-ip") == "127.0.0.1"     # off stays off


@pytest.mark.parametrize("change", ["whitelist", "hidden", "stopped", "wildcard", "no address", "public address"])
def test_it_closes_when_a_condition_stops_being_true(world, fake_door, monkeypatch, change):
    relay.turn_on(world)
    assert fake_door.open
    if change == "whitelist":
        world.set_prop("white-list", "false")
    elif change == "hidden":
        core.save_setting("share_mode", "hidden")
    elif change == "stopped":
        fake_door.up = False
    elif change == "wildcard":
        fake_door.local = False
    else:
        monkeypatch.setattr(platform, "lan_ip", lambda: "unknown" if change == "no address" else "8.8.8.8")
    assert relay.ensure(world) == "Friends on my Wi-Fi: closed" and fake_door.open is None
    assert relay.setting(world) == "on"                                  # the switch stays: it opens again when all is well


def test_a_new_wifi_address_reopens_on_it(world, fake_door, monkeypatch):
    relay.turn_on(world)
    monkeypatch.setattr(platform, "lan_ip", lambda: "192.168.44.2")
    assert relay.ensure(world) == "Friends on my Wi-Fi: open"
    assert fake_door.opened[-1][0] == "192.168.44.2"


def test_a_world_that_still_listens_everywhere_waits_for_a_restart_and_says_so(world, fake_door):
    fake_door.local = False
    st = relay.turn_on(world)
    assert not st["open"] and st["needs_restart"] and st["world_open_to_wifi"] and fake_door.opened == []
    st = relay.turn_off(world)
    assert st["needs_restart"] and st["world_open_to_wifi"]              # honest: off can't close what the world opened itself


def test_the_agent_opens_and_closes_it_with_the_world(world, fake_door, monkeypatch):
    seen = []
    monkeypatch.setattr(relay, "ensure", lambda s: seen.append(s.name))
    monkeypatch.setattr(agent, "reconcile", lambda *a: None)
    agent.tick({})
    assert seen == ["alpha"]


def test_banning_an_address_says_it_wont_stop_wifi_players(world, fake_door, capsys):
    relay.turn_on(world)
    fake_door.up = False
    capsys.readouterr()
    moderation.ban_ip(world, "192.168.9.9")
    assert "banning by address doesn't work" in capsys.readouterr().out
    with pytest.raises(Fail, match="lock out"):
        moderation.ban_ip(world, "127.0.0.1")


def test_screens_give_the_address_only_while_the_door_is_open(world, fake_door, monkeypatch):
    assert network.display_address(world)["wifi"] == f"{LAN}:25565"      # untouched world, no share mode: as before
    fake_door.up = False
    relay.turn_on(world)
    a = network.display_address(world)
    assert a["wifi"] is None and network.wifi_label(a) == "not open" and LAN not in network.invite(world)
    fake_door.up = True
    relay.ensure(world)
    assert network.display_address(world)["wifi"] == f"{LAN}:25565" and LAN in network.invite(world)
    core.save_setting("share_mode", "local")
    monkeypatch.setattr(share, "bonjour_alive", lambda: True)
    assert network.display_address(world)["wifi"] == f"{share.host()}:25565" and LAN not in network.invite(world)
    relay.turn_off(world)
    a = network.display_address(world)
    assert a["wifi"] is None and network.wifi_label(a) == "off" and "Address:" not in network.invite(world)
    core.save_setting("share_mode", "hidden")
    assert network.wifi_label(network.display_address(world)) == "hidden"


@pytest.mark.parametrize("conf,refused", [
    (None, True), ("", True), ("session-timeout=86400\n", True), ("# Set to -1 to disable.\nsession-timeout=-1\n", False),
    ("session-timeout = -1\n", False), ("# session-timeout=-1\nsession-timeout=60\n", True)])
def test_a_login_mod_that_remembers_addresses_keeps_the_door_shut_for_unpaid_accounts(world, fake_door, conf, refused):
    """Every Wi-Fi player arrives from this Mac's address, so a remembered login would let anyone take that name."""
    world.mods_dir.mkdir(exist_ok=True)
    (world.mods_dir / "easyauth-mc1-3.jar").write_bytes(b"x")
    world.set_prop("online-mode", "false")
    if conf is not None:
        (world.dir / "config" / "EasyAuth").mkdir(parents=True)
        (world.dir / "config" / "EasyAuth" / "main.conf").write_text(conf, encoding="utf-8")
    got = relay.blocked(world)
    assert (got and got[0]) == ("logins_remembered" if refused else None)
    world.set_prop("online-mode", "true")
    assert relay.blocked(world) is None                        # paid accounts are checked by Microsoft, not by address


def test_status_warns_about_what_the_switch_does_not_cover(world, fake_door):
    world.set_prop("online-mode", "true")
    assert relay.status(world)["warnings"] == []
    world.set_prop("online-mode", "false")
    world.mods_dir.mkdir(exist_ok=True)
    (world.mods_dir / "Geyser-Fabric-1.jar").write_bytes(b"x")
    warnings = " ".join(relay.status(world)["warnings"])
    assert "no login mod" in warnings and "Geyser" in warnings


def test_a_clone_does_not_inherit_the_switch():
    from mcctl import servers
    assert ".mc" in servers.COPY_SKIP


# ---------- how the world listens ----------
def test_only_a_world_on_loopback_counts_as_local(world, monkeypatch):
    monkeypatch.setattr(core.Server, "java_pid", lambda self: 4242)
    world.set_prop("rcon.port", "25575")

    def listening(*socks):
        monkeypatch.setattr(relay, "_listeners", lambda pid: (list(socks), []))
        return relay.local_only(world)
    assert listening(("127.0.0.1", 25565), ("::ffff:127.0.0.1", 25575), ("0.0.0.0", 8100)) is True   # a map mod is its own affair
    assert listening(("0.0.0.0", 25565)) is False
    assert listening(("127.0.0.1", 25565), ("0.0.0.0", 25575)) is False      # the console counts too
    assert listening(("::", 25565)) is False
    assert listening(("127.0.0.1", 9999)) is None                            # not listening yet: can't tell
    monkeypatch.setattr(core.Server, "java_pid", lambda self: None)
    assert relay.local_only(world) is None


def test_reading_this_processes_own_sockets():
    import os
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        tcp, _ = relay._listeners(os.getpid())
        assert ("127.0.0.1", s.getsockname()[1]) in tcp


@pytest.mark.parametrize("ip,good", [("192.168.1.4", True), ("10.0.0.2", True), ("172.20.1.1", True), ("127.0.0.1", False),
                                     ("169.254.1.1", False), ("8.8.8.8", False), ("unknown", False), ("", False),
                                     ("0.0.0.0", False), ("fd00::1", False)])
def test_only_a_home_or_office_address_is_ever_used(monkeypatch, ip, good):
    monkeypatch.setattr(platform, "lan_ip", lambda: ip)
    assert relay.lan_address() == (ip if good else None)


def test_only_neighbours_are_let_in():
    assert all(relay._allowed_peer(h) for h in ("127.0.0.1", "::1", "192.168.1.9", "10.1.1.1", "fe80::1%en0"))
    assert not any(relay._allowed_peer(h) for h in ("8.8.8.8", "2606:4700::1111", "nonsense", ""))


# ---------- the forwarding itself (loopback) ----------
def test_bytes_go_both_ways_and_closing_drops_everyone_at_once():
    async def go():
        async def echo(reader, writer):
            while data := await reader.read(1024):
                writer.write(b"echo:" + data)
                await writer.drain()
            writer.close()
        world = await asyncio.start_server(echo, "127.0.0.1", 0)
        door = relay.Relay("127.0.0.1", 0, target_port=world.sockets[0].getsockname()[1])
        await door.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", door.port)
        writer.write(b"hi")
        assert await asyncio.wait_for(reader.read(1024), 5) == b"echo:hi"
        door.close()
        try:
            assert await asyncio.wait_for(reader.read(1024), 2) == b""        # the player already inside is dropped
        except ConnectionError:
            pass
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", door.port)             # and nobody new gets in
        writer.close()
        world.close()
    asyncio.run(go())


def test_voice_packets_go_both_ways():
    async def go():
        loop = asyncio.get_running_loop()

        class Echo(asyncio.DatagramProtocol):
            def connection_made(self, t):
                self.t = t

            def datagram_received(self, data, addr):
                self.t.sendto(b"echo:" + data, addr)

        class Client(asyncio.DatagramProtocol):
            def __init__(self):
                self.got = asyncio.Queue()

            def datagram_received(self, data, addr):
                self.got.put_nowait(data)
        mod, _ = await loop.create_datagram_endpoint(Echo, local_addr=("127.0.0.1", 0))
        door = relay.Relay("127.0.0.1", 0, target_port=1, udp=0, udp_target=mod.get_extra_info("sockname")[1])
        await door.start()
        transport, client = await loop.create_datagram_endpoint(Client, remote_addr=("127.0.0.1", door.udp))
        for n in (1, 2):
            transport.sendto(b"%d" % n)
            assert await asyncio.wait_for(client.got.get(), 5) == b"echo:%d" % n
        door.close()
        transport.close()
        mod.close()
    asyncio.run(go())


def test_a_busy_voice_port_does_not_keep_the_game_shut():
    async def go():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
            taken.bind(("127.0.0.1", 0))
            door = relay.Relay("127.0.0.1", 0, target_port=1, udp=taken.getsockname()[1])
            await door.start()
            assert door.udp is None and door.server.is_serving()
            door.close()
    asyncio.run(go())


# ---------- the relay process, on this computer only (::1 in front of 127.0.0.1) ----------
def has_ipv6_loopback():
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@pytest.mark.skipif(sys.platform == "win32" or not has_ipv6_loopback(), reason="needs ::1")
def test_the_relay_process_closes_when_the_whitelist_goes_off_and_when_switched_off(world, tmp_path, monkeypatch):
    with socket.socket() as game:
        game.bind(("127.0.0.1", 0))
        game.listen()
        port = game.getsockname()[1]
        world.set_prop("server-port", str(port))
        script = tmp_path / "run_relay.py"
        script.write_text(textwrap.dedent(f"""
            import asyncio, sys
            sys.path.insert(0, {str(REPO)!r})
            from mcctl import core, relay
            core.Server.up = lambda self, sessions=None: True
            relay.local_only = lambda s: True
            relay.lan_address = lambda: "::1"                 # loopback stands in for the Wi-Fi address
            relay.CHECK_EVERY = 0.1
            asyncio.run(relay.serve({world.name!r}, "::1", {port}, None))
        """))

        def open_door():
            relay._save(world, "on")
            proc = subprocess.Popen([sys.executable, str(script), "mcctl.relay", world.name], stdout=subprocess.DEVNULL)
            deadline = time.time() + 20
            while relay.state(world).get("pid") != proc.pid:
                assert proc.poll() is None and time.time() < deadline
                time.sleep(0.05)
            return proc

        def connects():
            try:
                socket.create_connection(("::1", port), timeout=2).close()
                return True
            except OSError:
                return False
        proc = open_door()
        assert connects()
        world.set_prop("white-list", "false")
        assert proc.wait(timeout=20) == 0 and not connects() and not (world.state_dir / "relay.json").exists()
        world.set_prop("white-list", "true")
        proc = open_door()
        assert connects()
        began = time.time()
        relay.turn_off(world)
        assert not connects() and time.time() - began < 3
        proc.wait(timeout=20)


def test_spawn_never_opens_anything_in_tests_and_starts_only_the_relay_module(world, monkeypatch):
    assert relay.spawn(world, LAN, 25565, None) is False
    monkeypatch.delenv("MC_NO_RELAY")
    started = []

    def fake_popen(args, **kw):
        started.append((args, kw))
        world.state_dir.mkdir(exist_ok=True)
        (world.state_dir / "relay.json").write_text(json.dumps({"pid": 777}))
        return types.SimpleNamespace(pid=777, poll=lambda: None, terminate=lambda: None)
    monkeypatch.setattr(relay, "subprocess", types.SimpleNamespace(Popen=fake_popen, DEVNULL=subprocess.DEVNULL))
    assert relay.spawn(world, LAN, 25565, 24454) is True
    [(args, kw)] = started
    assert args[1:] == ["-m", "mcctl.relay", "alpha", LAN, "25565", "24454"] and kw["start_new_session"]
    assert kw["env"]["MC_HOME"] == str(core.ROOT)


def test_the_relay_refuses_to_start_unless_the_switch_is_on(world):
    with pytest.raises(Fail):
        relay.main(["alpha", LAN, "25565", "0"])
    relay._save(world, "on")
    with pytest.raises(Fail):
        relay.main(["alpha", "0.0.0.0", "25565", "0"])                    # only ever the Wi-Fi address
