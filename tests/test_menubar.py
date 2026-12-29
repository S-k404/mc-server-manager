"""The menu bar icon: the grass block, the pages, the buttons, the keyboard, and when the icon lives. Offline, and no AppKit needed: the
Cocoa layer is exercised against a recording stand-in, so typos in its own logic show up here instead of on the Mac."""
import importlib
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import types
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil
import pytest
from typer.testing import CliRunner

from mcctl import agent, backups, cat, cli, metrics, core, countdown, events, menubar, menuicon, network, platform, servers, share, vpn
from mcctl import container as dk
from mcctl import menupages as pg
from mcctl.core import Fail
from mcctl.resources import ServerStats, SystemStats

LAN = "10.77.88.99"                       # a distinctive fake Wi-Fi address: if it shows up on any page, something leaked
REAL_PORTAL_ANSWERS = menubar.portal_answers


@pytest.fixture(autouse=True)
def no_portal(monkeypatch):
    """Tests stay offline: whatever runs on port 8080 of this Mac is none of their business."""
    monkeypatch.setattr(menubar, "portal_answers", lambda url: False)


@pytest.fixture
def wifi(monkeypatch):
    monkeypatch.setattr(platform, "lan_ip", lambda: LAN)
    monkeypatch.setattr(platform, "vpn_active", lambda: False)


def system(**kw):
    base = dict(cpu_percent=12.0, per_cpu=[12.0], ram_used_gb=20.0, ram_total_gb=48.0, ram_percent=41.0, swap_used_gb=0.0,
                disk_free_gb=300.0, disk_total_gb=994.0, net_up_kbs=12.0, net_down_kbs=1500.0, battery=82, on_battery=False,
                load=(1.2, 0.9, 0.8))
    base.update(kw)
    return SystemStats(**base)


SETTINGS = {"difficulty": "normal", "gamemode": "survival", "pvp": "true", "allow-flight": "false", "hardcore": "false",
            "view-distance": "8", "simulation-distance": "8", "max-players": "20", "spawn-protection": "16",
            "player-idle-timeout": "0", "white-list": "true", "online-mode": "false", "motd": "A Minecraft Server",
            "autostart": "false", "keep_alive": "true", "autobackup": "true", "backup_keep": "5", "ram_gb": "8", "gc": "g1"}


def row(name="main", **kw):
    base = dict(name=name, state="running", label="26.3 Fabric", port=25565, players=["Steve", "Alex"], ops=["Alex"],
                max_players=20, tps=20.0, mspt=3.2, cpu=5.0, ram_gb=3.1, ram_max_gb=8, uptime_s=3700,
                addresses=[("This Mac", "localhost:25565"), ("Wi-Fi", f"{LAN}:25565")], whitelist="on | 4 players",
                last_backup=7200, backups=6, ops_count=2, banned_count=1, settings=dict(SETTINGS))
    base.update(kw)
    return pg.Row(**base)


def snap(*rows, **kw):
    return pg.Snapshot(list(rows), kw.pop("net", {}), kw.pop("system", system()), kw.pop("agent", "ok"), kw.pop("wanted_vpn", False),
                       1000.0, history=kw.pop("history", {}))


FULL_NET = {"vpn_on": True, "share_mode": "hidden", "docker": True, "tunnel": "ok", "forward_state": "running", "port": 49333,
            "proxy_up": True, "exit": "Amsterdam, NL", "latency": 84.0, "mac_vpn": True, "proton_lan": False, "forward_server": "main"}


def every_view(s, pending=None, luck=None):
    """[(name, blocks, height)] for every tab, every small tab and the list of worlds."""
    out = [(page, pg.build_page(page, s, None, luck, None, pending), pg.PAGE_H) for page in ("overview", "players")]
    out += [(f"settings {sub}", pg.build_page("settings", s, None, luck, sub, pending), pg.PAGE_H) for sub in pg.SERVER_SUBS]
    out += [(f"more {sub}", pg.build_page("more", s, None, luck, sub, pending), pg.PAGE_H) for sub in pg.MORE_SUBS]
    out.append(("worlds", pg.worlds_page(s, None, pending, 0, luck), pg.LIST_H))
    return out


def kinds(blocks):
    return [b.kind for b in blocks]


def labels(blocks):
    return {b.label: b for b in blocks}


def button_labels(blocks):
    return [b.label for b in blocks[-1].buttons]


def text_of(blocks):
    """Every string a page can show or copy."""
    out = []
    for b in blocks:
        out += [b.label, b.value, b.copy, b.tag]
        for button in b.buttons:
            out += [button.label, button.symbol, button.action, button.arg]
    return [t for t in out if t]


# ---------- the grass block ----------
def test_the_grass_block_is_a_textured_cube_inside_its_canvas():
    root = ET.fromstring(menuicon.svg("good", 72))
    ns = "{http://www.w3.org/2000/svg}"
    polygons = root.findall(f"{ns}polygon")
    assert len(polygons) == 3 * (1 + menuicon.GRID ** 2) + 1                 # three faces, their texels, the outline
    for p in polygons:
        for pair in p.get("points").split():
            x, y = map(float, pair.split(","))
            assert -0.01 <= x <= menuicon.SIZE + 0.01 and -0.01 <= y <= menuicon.SIZE + 0.01
    cx, cy, r = menuicon.BADGE
    edge = r + menuicon.BADGE_RING / 2
    assert cx + edge <= menuicon.SIZE and cx - edge >= 0 and cy + edge <= menuicon.SIZE and cy - edge >= 0   # the dot is not clipped
    assert root.find(f"{ns}circle").get("fill") == menuicon.LEVEL_HEX["good"]
    assert len(ET.fromstring(menuicon.svg("bad", dot=False)).findall(f"{ns}circle")) == 0


def test_it_is_a_grass_block_green_on_top_and_dirt_below_a_ragged_grass_edge():
    assert all(set(row) <= set("abc") for row in menuicon.TEXELS["top"])                         # the top is all grass
    for side in ("left", "right"):
        rows = menuicon.TEXELS[side]
        assert set(rows[0]) <= set("abc")                                                        # a strip of grass along the top edge
        assert set(rows[1]) & set("abc") and set(rows[1]) & set("oldg")                          # ragged: grass and dirt in the next row
        assert set("".join(rows[2:])) <= set("oldg")                                             # dirt (and the odd pebble) below
    top, side = menuicon.face_color("top"), menuicon.face_color("left")
    assert top[1] > top[0] and top[1] > top[2]                                                   # the top face is green
    assert side[0] > side[2] and side[0] > side[1] * 0.9                                         # the sides are brown underneath


def test_every_texel_is_a_known_shade_and_the_faces_are_lit_top_to_right():
    for face, rows in menuicon.TEXELS.items():
        assert len(rows) == menuicon.GRID and all(len(r) == menuicon.GRID and set(r) <= set(menuicon.PALETTE) for r in rows)
    brightness = {f: sum(menuicon.face_color(f)) for f in menuicon.FACES}
    assert brightness["top"] > brightness["left"] > brightness["right"]
    assert set(menuicon.LEVEL_COLOR) == set(menuicon.LEVEL_HEX) == set(pg.RANK)


# ---------- status words ----------
def test_the_icon_shows_the_worst_thing_going_on():
    assert pg.level(snap()) == "off"
    assert pg.level(snap(row(state="stopped", players=[]))) == "off"
    assert pg.level(snap(row())) == "good"
    assert pg.level(snap(row(state="starting"))) == "busy"
    assert pg.level(snap(row(busy="backing up"))) == "busy"
    assert pg.level(snap(row(tps=9.0))) == "warn"
    assert pg.level(snap(row(state="crashed", players=[]), row("b", tps=9.0))) == "bad"
    assert pg.level(snap(row(), agent="down")) == "warn"
    assert pg.level(snap(row(), net={"vpn_on": True, "tunnel": "down"}, wanted_vpn=True)) == "warn"
    assert pg.level(snap(row(), net={"vpn_on": True, "tunnel": "down"}, wanted_vpn=False)) == "good"   # nobody asked for it
    assert pg.level(snap(row(), net={"vpn_on": True, "docker": False}, wanted_vpn=True)) == "warn"


def test_headline_summary_and_player_count_next_to_the_icon():
    assert pg.summary(snap()) == "No servers yet"
    assert pg.summary(snap(row(state="stopped", players=[]))) == "Everything is stopped"
    assert pg.summary(snap(row())) == "main online | 2 players"
    assert pg.summary(snap(row(players=["Steve"]))) == "main online | 1 player"
    assert pg.summary(snap(row(players=[]), row("b", state="stopped"))) == "main online"
    assert pg.summary(snap(row(), row("b"), row("c", state="stopped", players=[]))) == "2 of 3 servers online | 4 players"
    assert pg.summary(snap(row(state="starting", players=[]))) == "main is starting"
    assert pg.headline(snap(row(state="crashed", players=[]))) == ("main crashed", "bad")
    assert pg.headline(snap(row())) == ("main online | 2 players", "good")
    assert pg.bar_title(snap(row(), row("b", players=["Zed"]))) == "3"
    assert pg.bar_title(snap(row(players=[]))) == ""
    assert pg.bar_title(snap(row()), show=False) == ""
    assert pg.bar_title(snap(row(state="stopped", players=["ghost"]))) == ""


def test_state_words_and_the_buttons_that_make_sense():
    assert pg.state_word(row()) == "Online" and pg.state_word(row(state="crashed")) == "Crashed"
    assert pg.state_word(row(busy="backing up")) == "Backing up" and pg.state_word(row(tps=9.0)) == "Lagging"
    assert pg.state_word(row(countdown="restart", countdown_left=45)) == "Restarting in 0:45"

    def enabled(r):
        return {b.label: b.enabled for b in pg.actions(r)}
    assert enabled(row()) == {"Stop": True, "Restart": True, "Back up": True}                      # only what can be done now ...
    assert enabled(row(state="stopped", players=[])) == {"Start": True, "Back up": True}           # ... not four buttons with two dimmed
    assert enabled(row(state="crashed", players=[])) == {"Start": True, "Back up": True}
    assert enabled(row(state="starting")) == {"Stop": True}
    assert [b.primary for b in pg.actions(row(state="stopped", players=[]))] == [True, False]      # only Start is green
    assert not any(b.primary for b in pg.actions(row()))
    assert enabled(row(busy="stopping")) and not any(enabled(row(busy="stopping")).values())      # one operation at a time
    assert not any(enabled(row(state="stopped", players=[], busy="backing up")).values())
    cancel = pg.actions(row(countdown="stop", countdown_left=30))
    assert [(b.label, b.action) for b in cancel] == [("Cancel stop", "cancel")]


def test_stopping_asks_only_when_players_would_be_cut_off():
    title, text, warn_label, now_label = pg.warning(row(), "stop")
    assert title == "2 players online on main" and "one minute" in text
    assert (warn_label, now_label) == ("Warn Players, Stop in 1 Minute", "Stop Now")
    assert pg.warning(row(), "restart")[3] == "Restart Now"
    assert pg.warning(row(players=[]), "stop") is None and pg.warning(row(state="stopped"), "stop") is None
    assert pg.warning(row(), "backup") is None and pg.warning(None, "stop") is None


# ---------- the pages ----------
def busy_everything(monkeypatch):
    """The fullest snapshot there is: every page at its worst."""
    for i in range(10):
        events.add("main", "start", "started with a rather long description " * 3, when=1_700_000_000 + i)
    full = [("This Mac", "localhost:25565"), ("Wi-Fi", f"{LAN}:25565"), ("Internet", "203.0.113.2:49333")]
    rows = [row(players=[f"Player{n}" for n in range(12)], addresses=full), row("modded", state="crashed", players=[]), row("third")]
    rows += [row(f"world-with-a-very-long-name-{n}", state="stopped", players=[]) for n in range(9)]
    return snap(*rows, net=dict(FULL_NET), wanted_vpn=True, agent="down")


def test_every_page_fits_its_space_and_stays_ascii(monkeypatch):
    s = busy_everything(monkeypatch)
    why = pg.Pending("main", "start", phase="failed", message="Couldn't start: " + "a long reason that goes on and on " * 6)
    stopped = snap(row(state="stopped", players=[]), net={"vpn_on": False, "mac_vpn": False})
    served = snap(row(mcserve=True))
    for name, what in (("full", s), ("stopped", stopped), ("empty", snap()), ("mc serv", served)):
        for pending in (None, {"main": why}, {"main": pg.Pending("main", "stop")}):
            for luck in (None, 0.0):
                for view, blocks, height in every_view(what, pending, luck):
                    total = pg.layout(blocks, height=height)[1]
                    assert total <= height, f"{name} / {view} is {total} points tall, there are {height}"
                    for t in text_of(blocks):
                        assert all(32 <= ord(c) < 127 or c in "\t\n" for c in t), (view, t)


def test_everything_that_can_be_clicked_is_big_enough_and_nothing_overlaps(monkeypatch):
    s = busy_everything(monkeypatch)
    s.portal = "http://localhost:8080"
    stopped = snap(row(state="stopped", players=[]))
    views = every_view(s) + every_view(stopped) + every_view(snap(row(mcserve=True)))
    for view, blocks, height in views:
        regions = [r for p in pg.layout(blocks, height=height)[0] for r in p.regions]
        for r in regions:
            assert r.w >= pg.MIN_HIT and r.h >= pg.MIN_HIT, (view, r)
            assert 0 <= r.x and r.x + r.w <= pg.PAGE_W + 0.01 and 0 <= r.y and r.y + r.h <= height, (view, r)
        for i, a in enumerate(regions):
            for b in regions[i + 1:]:
                assert a.x + a.w <= b.x + 0.01 or b.x + b.w <= a.x + 0.01 or a.y + a.h <= b.y or b.y + b.h <= a.y, (view, a, b)
    for regions in (pg.header_regions(s, "overview"), pg.footer("main", "http://localhost:8080")):
        assert all(r.w >= pg.MIN_HIT and r.h >= pg.MIN_HIT and 0 <= r.x and r.x + r.w <= pg.POP_W for r in regions)


def test_every_button_and_switch_has_a_tip_and_something_to_say(monkeypatch):
    s = busy_everything(monkeypatch)
    for view, blocks, height in every_view(s) + every_view(snap(row(state="stopped", players=[]))):
        for p in pg.layout(blocks, height=height)[0]:
            for r in p.regions:
                assert r.spoken or r.tip, (view, r)
                if p.block.kind in ("buttons", "stepper", "toggle", "world") and r.action:
                    assert r.tip, (view, r)
    assert all(r.spoken for r in (*pg.header_regions(s, "more"), *pg.footer("main", "u")))


def test_overview_shows_status_players_address_and_memory_and_ends_with_its_buttons():
    blocks = pg.build_page("overview", snap(row()), "main")
    assert [(b.kind, b.label) for b in blocks][:-1] == [("hero", "Online"), ("kv", "Players"), ("kv", "Address"), ("bar", "Memory")]
    values = {b.label: b.value for b in blocks if b.kind in ("kv", "bar")}
    assert values == {"Players": "2 of 20", "Address": f"{LAN}:25565", "Memory": "3.1 of 8 GB"}   # technical numbers are under More
    assert button_labels(blocks) == ["Stop", "Restart", "Back up"]
    assert labels(blocks)["Players"].action == "page" and labels(blocks)["Address"].copy == f"{LAN}:25565"
    stopped = pg.build_page("overview", snap(row(state="stopped", players=[])), "main")
    assert [(b.kind, b.label) for b in stopped][:-1] == [("hero", "Stopped"), ("kv", "Last backup"), ("kv", "Address")]
    assert pg.build_page("overview", snap(), None)[0].label == "No worlds yet"


def test_the_overview_says_when_another_world_or_the_helper_needs_a_look():
    s = snap(row(), row("sky", state="crashed", players=[]))
    banner = pg.build_page("overview", s, "main")[0]
    assert (banner.kind, banner.label, banner.level, banner.action, banner.arg) == ("banner", "sky crashed", "bad", "world", "sky")
    assert pg.build_page("overview", s, "sky")[0].kind == "hero"                             # its own page shows it already
    down = pg.build_page("overview", snap(row(), agent="down"), "main")[0]
    assert (down.action, down.arg) == ("more", "activity")
    net = pg.build_page("overview", snap(row(), net={"vpn_on": True, "tunnel": "down"}, wanted_vpn=True), "main")[0]
    assert (net.label, net.action, net.arg) == ("Internet play is down", "more", "internet")


def test_more_holds_the_technical_numbers():
    blocks = pg.build_page("more", snap(row()), "main")
    assert blocks[0].kind == "tabs" and [b.arg for b in blocks[0].buttons] == list(pg.MORE_SUBS) and blocks[0].buttons[0].primary
    by = labels(blocks)
    assert by["Tick"].value == "3.2 ms | 20.0 TPS" and by["CPU"].value == "5%" and by["Port"].value == "25565"
    assert by["Version"].value == "26.3 Fabric" and by["Up for"].value == "1h 1m"
    assert by["Whitelist"].value == "on | 4 players" and by["Operators and bans"].value == "2 ops | 1 banned"
    assert by["Last backup"].value == "2 h ago | 6 kept"
    stopped = labels(pg.build_page("more", snap(row(state="stopped", players=[])), "main", sub="world"))
    assert "Tick" not in stopped and "Port" in stopped


def test_players_page_lists_names_marks_ops_and_reaches_the_rest():
    blocks = pg.build_page("players", snap(row(players=["steve", "Alex", "Zed"])), "main")
    players = [(b.label, b.tag) for b in blocks if b.kind == "player"]
    assert players == [("Alex", "OP"), ("steve", ""), ("Zed", "")]               # sorted without regard to case
    assert blocks[0].label == "Online (3 of 20)"
    names = [f"p{n:02d}" for n in range(11)]
    many = pg.build_page("players", snap(row(players=names)), "main")
    more = next(b for b in many if b.kind == "more")
    assert sum(b.kind == "player" for b in many) == pg.PLAYERS_SHOWN == 8
    assert (more.label, more.action, more.arg) == ("+3 more", "players", "8")
    why = {"main": pg.Pending("main", "invite", phase="failed", message="Couldn't copy the invite: " + "no clipboard " * 9)}
    short = pg.build_page("players", snap(row(players=names)), "main", pending=why)
    assert sum(b.kind == "player" for b in short) == 6 and pg.layout(short)[1] <= pg.PAGE_H         # a message takes the room of two
    rest = pg.build_page("players", snap(row(players=names)), "main", start=8)
    assert [b.label for b in rest if b.kind == "player"] == names[8:]
    assert next(b for b in rest if b.kind == "more").arg == "0"                                   # and round to the start again
    assert pg.build_page("players", snap(row(players=[])), "main")[0].label == "No one online"
    assert "stopped" in pg.build_page("players", snap(row(state="stopped")), "main")[0].label


def test_network_page_covers_docker_vpn_forwarding_and_the_address():
    internet = [("This Mac", "localhost:25565"), ("Internet", "203.0.113.2:49333")]
    def network_blocks(s):
        return pg.build_page("more", s, "main", sub="internet")
    blocks = network_blocks(snap(row(addresses=internet), net=dict(FULL_NET)))
    shown = {b.label: (b.value, b.level, b.copy) for b in blocks if b.kind == "kv"}
    assert shown["Sharing"][0] == "Hidden" and shown["Wi-Fi"] == ("hidden", "off", "")
    assert shown["Docker"] == ("running", "good", "") and shown["VPN tunnel"] == ("healthy", "good", "")
    assert shown["Forwarder"][0] == "running" and shown["Forwarded port"] == ("49333", "good", "")
    assert shown["Address"] == ("203.0.113.2:49333", "good", "203.0.113.2:49333")             # one click copies it
    assert shown["Exit"][0] == "Amsterdam, NL | 84 ms" and shown["Sign-in proxy"][0] == "up"
    assert shown["This Mac's VPN"] == ("on | blocks the Wi-Fi", "warn", "")
    down = dict(FULL_NET, tunnel="down", port=None, docker=False, forward_state="exited", proxy_up=False, exit=None, mac_vpn=False)
    shown = {b.label: (b.value, b.level) for b in network_blocks(snap(row(addresses=internet), net=down)) if b.kind == "kv"}
    assert shown["Docker"] == ("not running", "bad") and shown["VPN tunnel"] == ("stopped", "bad")
    assert shown["Forwarded port"][0] == "waiting for Proton" and shown["Address"][0] == "not ready"
    off = {b.label: b.value for b in network_blocks(snap(row(), net={"vpn_on": False})) if b.kind == "kv"}
    assert off["Docker VPN"] == "not set up" and off["This Mac's VPN"] == "off"
    local = network_blocks(snap(row(addresses=[("Local name", "mc-ab12.local:25565")]), net={"share_mode": "local"}))
    assert any(b.label == "Local name" and b.copy == "mc-ab12.local:25565" for b in local)


def test_mac_and_activity_pages(monkeypatch):
    s = snap(row(), row("modded", state="stopped", players=[]), system=system(on_battery=True, battery=15))
    blocks = pg.build_page("more", s, sub="mac")
    by = labels(blocks[1:])
    assert by["CPU"].value == "12%" and by["Memory"].value == "20.0 of 48 GB" and by["Disk"].value == "300 GB free"
    assert by["Network"].value == "up 12 KB/s | down 1.5 MB/s" and by["Battery"].level == "warn"
    assert [b.label for b in blocks if b.kind == "kv" and b.level][-1] == "main"            # only worlds that are up
    assert pg.build_page("more", pg.Snapshot(), sub="mac")[1].kind == "note"
    events.add("main", "backup", "world-1.zip (40 MB, verified)")
    events.add("", "vpn", "forwarded port changed")
    shown = pg.build_page("more", s, "main", sub="activity")
    recent = [b for b in shown if b.kind == "event"]
    assert [b.value for b in recent] == ["forwarded port changed", "main: world-1.zip (40 MB, verified)"]      # newest first
    assert recent[1].level == "busy" and len(recent[0].label) == 5
    assert {b.label: b.value for b in shown if b.kind == "kv"} == {"Background helper": "running"}


# ---------- the cat ----------
def cats(blocks):
    return [b.label for b in blocks if b.kind == "cat"]


def art_of(where, luck):
    """The cat a place gives for a roll of the popover's luck."""
    return cat.pick(where, luck / pg.CAT_CHANCE)


def made_for(where):
    """Every art that suits a place."""
    return {art for art, _color, _mood in cat.everything(cat.WHERE[where])}


def test_a_cat_shows_up_now_and_then_on_an_empty_page():
    stopped = snap(row(state="stopped", players=[]))
    quiet = snap(row(players=[]))
    last = pg.CAT_CHANCE - 0.001
    assert cats(pg.build_page("players", quiet, "main", luck=0.0)) == [art_of("quiet", 0.0)]
    assert cats(pg.build_page("players", quiet, "main", luck=last)) == [art_of("quiet", last)]
    assert cats(pg.build_page("players", stopped, "main", luck=0.0)) == [art_of("stopped", 0.0)]     # a sleeping one for a stopped world
    assert cats(pg.build_page("more", quiet, "main", luck=0.0, sub="activity")) == [art_of("log", 0.0)]     # nothing in the log yet
    assert cats(pg.build_page("overview", snap(), None, luck=0.0)) == [art_of("free", 0.0)]          # no worlds at all
    for luck in (None, pg.CAT_CHANCE, 0.9):                                                          # no luck, or cats switched off
        assert not any(cats(blocks) for _, blocks, _ in every_view(stopped, luck=luck) + every_view(quiet, luck=luck))
    seen = {cats(pg.build_page("players", stopped, "main", luck=i / 1000 * pg.CAT_CHANCE))[0] for i in range(1000)}
    assert len(seen) > 300                                                                               # a lot of different ones can turn up
    assert seen <= made_for("stopped") and any("zzZ" in art for art in seen)                             # only ones that suit a stopped server
    crashed = snap(row(state="crashed", players=[]))
    starting = snap(row(state="starting", players=[]))
    arts = {cats(pg.build_page("players", crashed, "main", luck=i / 400 * pg.CAT_CHANCE))[0] for i in range(400)}
    assert arts <= made_for("crashed") and not arts & made_for("stopped") and any("sob" in a or "RIP" in a for a in arts)
    arts = {cats(pg.build_page("players", starting, "main", luck=i / 400 * pg.CAT_CHANCE))[0] for i in range(400)}
    assert arts <= made_for("starting") and not arts & made_for("stopped")


def test_a_cat_only_appears_where_there_is_nothing_else():
    busy = snap(row(), net=dict(FULL_NET))
    events.add("main", "start", "started")
    for view, blocks, _ in every_view(busy, luck=0.0):                          # players online, events in the log, a running world
        assert cats(blocks) == [], view
    stopped = snap(row(state="stopped", players=[]))
    for view, blocks, _ in every_view(stopped, luck=0.0):                       # only the pages that would be empty
        assert not cats(blocks) or any(b.kind == "note" for b in blocks), view
    assert cats(pg.build_page("overview", stopped, "main", luck=0.0)) == []


def test_the_cat_fits_on_its_page_and_is_ascii():
    for state in ("stopped", "running"):
        s = snap(row(state=state, players=[]), net=dict(FULL_NET))
        for view, blocks, height in every_view(s, luck=0.0) + every_view(snap(), luck=0.0):
            placed, total = pg.layout(blocks, height=height)
            assert total <= height, f"{view} with a cat is {total} points tall"
            assert not any(p.regions for p in placed if p.block.kind == "cat")                  # a cat is not a button
            for art in cats(blocks):
                assert all(32 <= ord(c) < 127 or c == "\n" for c in art) and max(map(len, art.splitlines())) <= 40
    page, _ = pg.layout(pg.build_page("players", snap(row(state="stopped", players=[])), "main", luck=0.0))
    assert [p.block.kind for p in page] == ["note", "cat", "buttons"] and page[1].y + page[1].h <= page[2].y


def test_cats_follow_mc_cat_off_and_the_environment(monkeypatch):
    monkeypatch.delenv("MC_NO_CAT", raising=False)
    assert cat.wanted() is True
    core.save_setting("cats", False)
    assert cat.wanted() is False
    core.save_setting("cats", True)
    monkeypatch.setenv("MC_NO_CAT", "1")
    assert cat.wanted() is False and cat.enabled() is False
    assert "menubar" in cli.CAT_AFTER                                                          # and one after `mc menubar`, as after `mc start`


# ---------- the popover's frame: picker, tabs, cards, footer ----------
def test_the_top_is_a_world_picker_and_four_named_tabs():
    s = snap(row(), row("modded", state="stopped", players=[]))
    top, *tabs = pg.header_regions(s, "players", "main")
    assert (top.action, top.x, top.w, top.h) == ("worlds", pg.PAGE_X, pg.PAGE_W, pg.PICKER_H) and "main, Online" in top.spoken
    assert [t.arg for t in tabs] == list(pg.TABS) and [pg.TAB_TITLES[t.arg] for t in tabs] == ["Overview", "Players", "Settings", "More"]
    assert all(t.action == "page" and t.role == "tab" and t.h >= pg.MIN_HIT for t in tabs) and [t.on for t in tabs] == [False, True, False, False]
    assert tabs[0].x == pg.PAGE_X and abs(tabs[-1].x + tabs[-1].w - (pg.PAGE_X + pg.PAGE_W)) < 0.01
    assert pg.header_regions(s, "players", "main", list_open=True) == (top,)          # the list covers the tabs
    assert pg.picker(s, "modded") == ("modded", "Stopped", "off") and pg.picker(snap()) == ("No worlds yet", "", "off")
    assert pg.picker(s, "main", {"main": pg.Pending("main", "stop")}) == ("main", "Stopping...", "busy")


def test_the_footer_has_the_dashboard_quit_and_mc_serv_only_when_its_page_answers():
    dashboard, quit_ = pg.footer("main")
    assert (dashboard.action, dashboard.arg, quit_.action) == ("dashboard", "main", "quit")
    assert dashboard.x == pg.PAGE_X and abs(quit_.x + quit_.w - (pg.PAGE_X + pg.PAGE_W)) < 0.01
    dashboard, portal, quit_ = pg.footer("main", "http://localhost:8080")
    assert (portal.action, portal.arg) == ("portal", "http://localhost:8080")
    assert dashboard.x + dashboard.w <= portal.x and portal.x + portal.w <= quit_.x and portal.h == pg.FOOT_H >= pg.MIN_HIT


def test_the_bands_of_the_popover_follow_each_other_and_its_size_never_changes():
    assert pg.PICKER_Y + pg.PICKER_H < pg.TABS_Y and pg.TABS_Y + pg.TABS_H < pg.PAGE_Y and pg.PAGE_Y + pg.PAGE_H < pg.FOOT_Y
    assert pg.FOOT_Y + pg.FOOT_H < pg.POP_H and pg.PAGE_X * 2 + pg.PAGE_W == pg.POP_W >= 380
    assert pg.LIST_Y == pg.TABS_Y and pg.LIST_Y + pg.LIST_H == pg.PAGE_Y + pg.PAGE_H            # the list stops where a page stops


def test_rows_sit_in_cards_with_a_hairline_between_them():
    placed, _ = pg.layout(pg.build_page("more", snap(row(), net=dict(FULL_NET)), "main", sub="internet"))
    spans = pg.cards(placed)
    assert [len(lines) for _, _, lines in spans] == [1, 7]                                       # Join (2 rows), Internet play (8 rows)
    for y, h, lines in spans:
        assert h > 0 and all(y < line < y + h for line in lines)
    placed, _ = pg.layout(pg.build_page("overview", snap(row()), "main"))
    (y, h, lines), = pg.cards(placed)
    assert len(lines) == 2 and y >= placed[0].h and y + h <= placed[-1].y                        # three rows below the hero card, buttons outside
    placed, _ = pg.layout(pg.build_page("players", snap(row(players=[])), "main", luck=0.0))
    assert not pg.cards(placed)                                                                  # a note and a cat are not rows


def test_the_menu_bar_page_switches_the_icons_own_settings():
    s = snap(row())
    blocks = pg.build_page("more", s, "main", sub="menubar")
    toggles = [(b.label, b.value, b.tag) for b in blocks if b.kind == "toggle"]
    assert toggles == [("Show player count", "on", "menubar_count"), ("Show the icon when a world starts", "on", "menubar"),
                       ("Keep the icon when nothing runs", "on", "menubar_stay"), ("Cats on empty pages", "on", "cats")]
    assert labels(blocks)["mc serv address"].value == "localhost:8080" and labels(blocks)["mc serv address"].action == "address"
    s.prefs.update(cats=False, menubar_stay=False)
    blocks = pg.build_page("more", s, "main", sub="menubar")
    assert [b.value for b in blocks if b.kind == "toggle"] == ["on", "on", "off", "off"]
    assert "leaves about 20 seconds" in blocks[-1].label
    placed, total = pg.layout(blocks)
    assert total <= pg.PAGE_H
    click = pg.hit(placed, 40, next(p.y for p in placed if p.block.tag == "cats") + 5)
    assert (click.action, click.arg, click.role, click.on) == ("toggle", "cats", "check", False)


def test_toggling_a_setting_writes_it_and_only_the_icons_own_settings_can_be_toggled():
    assert menubar.prefs() == {"menubar_count": True, "menubar": True, "menubar_stay": True, "cats": True}
    assert menubar.toggle_pref("cats") is False and core.setting("cats") is False
    assert menubar.prefs()["cats"] is False
    assert menubar.toggle_pref("cats") is True
    assert menubar.toggle_pref("menubar_count") is False and menubar.count_enabled() is False
    assert pg.bar_title(snap(row()), menubar.prefs()["menubar_count"]) == ""
    for key in ("share_mode", "webhook_url", "nonsense"):                                        # nothing else is reachable from here
        with pytest.raises(Fail):
            menubar.toggle_pref(key)
    assert core.setting("share_mode") is None


def test_a_players_head_is_the_same_every_time_and_made_of_known_pixels():
    rows, colors = menuicon.face("Steve")
    assert menuicon.face("steve") == menuicon.face("STEVE") == (rows, colors)
    assert len(rows) == 8 and all(len(r) == 8 for r in rows) and set("".join(rows)) <= set(colors)
    heads = {tuple(sorted(menuicon.face(n)[1].items())) for n in ("Steve", "Alex", "player", "BuIlder1", "Zed", "Mia", "Notch")}
    assert len(heads) > 3                                                                          # different names, different heads
    assert len(menuicon.XP_GREEN) == 3 == len(menuicon.OP_GOLD)


# ---------- depth: charts, the invite, the list of worlds ----------
def test_the_overview_opens_with_a_card_for_the_state_and_a_chart_of_the_last_hour():
    history = {"servers": {"main": {"players": [0, 1, 2, 2, 3], "mspt": [2.0, 3.0]}}, "cpu": [5, 9, 4]}
    hero = pg.build_page("overview", snap(row(), history=history), "main")[0]
    assert (hero.kind, hero.label, hero.level, hero.values, hero.tag) == ("hero", "Online", "good", (0, 1, 2, 2, 3), "players, last hour")
    assert hero.value == "26.3 Fabric | up 1h 1m"
    quiet = pg.build_page("overview", snap(row(state="stopped", players=[], uptime_s=None), history=history), "main")[0]
    assert (quiet.label, quiet.level, quiet.values, quiet.value) == ("Stopped", "off", (), "26.3 Fabric")   # no chart of nothing
    assert pg.build_page("overview", snap(row(state="crashed", players=[])), "main")[0].level == "bad"


def test_the_hero_chart_starts_after_the_state_word_never_under_it():
    x, w, gap = pg.hero_chart(60)                                                                   # "Online": the chart keeps its place
    assert (x, x + w, gap) == (pg.HERO_CHART_X, pg.PAGE_W - pg.PAD, 1.5)
    for word_w in (140, 165.4, 180):                                                               # "Restarting in 0:40" is about 165 wide
        x, w, gap = pg.hero_chart(word_w)
        assert x >= pg.PAD + pg.HERO_DOT + word_w + pg.HERO_CHART_GAP and x + w == pg.PAGE_W - pg.PAD
        assert w >= pg.HERO_CHART_MIN and (w - gap * 29) / 30 >= 1.0                               # all 30 bars still fit, thinner gaps
    assert pg.hero_chart(pg.PAGE_W) is None                                                        # no room: the word wins, no chart


def test_the_players_page_has_a_button_that_copies_the_invite():
    blocks = pg.build_page("players", snap(row()), "main")
    button = blocks[-1].buttons[0]
    assert (blocks[-1].kind, button.label, button.action, button.arg) == ("buttons", "Copy invite for friends", "invite", "main")
    assert any(b.kind == "buttons" and b.buttons[0].action == "invite" for b in pg.build_page("players", snap(row(state="stopped")), "main"))


def test_the_activity_page_charts_the_last_hour():
    assert not [b for b in pg.build_page("more", snap(row()), "main", sub="activity") if b.kind == "spark"]   # no log yet: nothing to chart
    events.add("main", "start", "started")
    history = {"servers": {"main": {"players": [0, 2, 3], "mspt": [2.0, 4.0, 3.0]}}, "cpu": [5, 9, 4]}
    blocks = pg.build_page("more", snap(row(), history=history), "main", sub="activity")
    charts = {b.label: (b.value, b.values) for b in blocks if b.kind == "spark"}
    assert charts == {"Players": ("2", (0, 2, 3)), "Tick (ms)": ("3.2", (2.0, 4.0, 3.0)), "Mac CPU": ("12%", (5, 9, 4))}
    assert pg.layout(blocks)[1] <= pg.PAGE_H


def test_the_list_has_every_world_with_its_own_start_or_stop():
    s = snap(row(), row("modded", state="stopped", players=[]), row("test", state="crashed", players=[]),
             row("family", mcserve=True), portal="http://localhost:8080")
    blocks = pg.worlds_page(s, "modded")
    worlds = [b for b in blocks if b.kind == "world"]
    assert [(b.label, b.value, b.level, b.buttons[0].label, b.buttons[0].action) for b in worlds] == [
        ("main", "Online, 2 players", "good", "Stop", "stop"), ("modded", "Stopped", "off", "Start", "start"),
        ("test", "Crashed", "bad", "Start", "start"), ("family", "Online, 2 players, run by mc serv", "good", "Stop", "portal")]
    assert [b.tag for b in worlds] == ["", "current", "", ""]
    button, line = pg.layout(blocks, height=pg.LIST_H)[0][1].regions
    assert (button.action, button.arg, line.action, line.arg) == ("stop", "main", "world", "main") and line.x + line.w <= button.x
    assert pg.worlds_page(snap(), None)[0].label == "No worlds yet"


def test_a_long_list_of_worlds_scrolls_and_every_one_can_be_reached():
    s = snap(*(row(f"w{n:02d}", state="stopped", players=[]) for n in range(12)))

    def shown(top):
        blocks = pg.worlds_page(s, None, None, top)
        return [b.label for b in blocks if b.kind == "world"], [(b.label, b.arg) for b in blocks if b.kind == "more"]
    assert shown(0) == ([f"w{n:02d}" for n in range(7)], [("5 more below", "1")])
    assert shown(99) == ([f"w{n:02d}" for n in range(5, 12)], [("5 more above", "-1")])         # kept inside the list
    assert pg.world_top(12, -4) == 0 and pg.world_top(3, 2) == 0
    assert pg.layout(pg.worlds_page(s, None, None, 2), height=pg.LIST_H)[1] <= pg.LIST_H


# ---------- the server settings editor ----------
def editor(sub, r=None, **kw):
    return pg.build_page("settings", snap(r or row(**kw)), "main", sub=sub)


def rows_of(blocks):
    return {b.label: b for b in blocks if b.kind in ("toggle", "stepper", "kv")}


def test_the_editor_has_tabs_and_a_row_per_setting_with_the_value_a_tap_would_set():
    blocks = editor("play", state="stopped", players=[])
    assert blocks[0].kind == "tabs" and [(b.label, b.arg, b.primary) for b in blocks[0].buttons] == [
        ("Play", "play", True), ("World", "world", False), ("Access", "access", False), ("Auto", "auto", False)]
    by = rows_of(blocks)
    assert list(by) == ["Difficulty", "Game mode", "Players can fight", "Allow flight", "Hardcore"]
    prev, nxt = by["Difficulty"].buttons                                                                          # peaceful easy normal hard
    assert (prev.arg, nxt.arg) == (pg.set_arg("main", "difficulty", "easy"), pg.set_arg("main", "difficulty", "hard"))
    assert (by["Difficulty"].value, by["Difficulty"].kind) == ("normal", "stepper")
    pvp, flight = by["Players can fight"], by["Allow flight"]
    assert (pvp.value, pvp.action, pvp.tag) == ("on", "set", "main\tpvp\tfalse")                                  # on now: a tap turns it off
    assert (flight.value, flight.tag) == ("off", "main\tallow-flight\ttrue")
    wrap = editor("play", row(state="stopped", players=[], settings={**SETTINGS, "difficulty": "hard"}))
    assert rows_of(wrap)["Difficulty"].buttons[1].arg == pg.set_arg("main", "difficulty", "peaceful")              # the choices wrap round
    assert [b.kind for b in blocks][-1] == "hint" and "when the world starts" in blocks[-1].label


def test_whole_number_settings_step_and_stop_at_their_limits():
    by = rows_of(editor("world", state="stopped", players=[]))
    minus, plus = by["View distance"].buttons
    assert (minus.arg, plus.arg) == (pg.set_arg("main", "view-distance", 7), pg.set_arg("main", "view-distance", 9))
    assert minus.enabled and plus.enabled and by["Kick if idle (minutes)"].buttons[1].arg == pg.set_arg("main", "player-idle-timeout", 5)
    low = rows_of(editor("world", row(state="stopped", players=[], settings={**SETTINGS, "view-distance": "2", "max-players": "32"})))
    assert not low["View distance"].buttons[0].enabled and low["View distance"].buttons[1].enabled
    high = rows_of(editor("world", row(state="stopped", players=[], settings={**SETTINGS, "view-distance": "32"})))
    assert not high["View distance"].buttons[1].enabled and high["View distance"].buttons[0].arg == pg.set_arg("main", "view-distance", 31)
    placed, _ = pg.layout(editor("world", state="stopped", players=[]))
    steppers = [p for p in placed if p.block.kind == "stepper"]
    assert len(steppers) == 5 and all(len(p.regions) == 2 and p.regions[1].action == "set" for p in steppers)
    assert [p.regions[0].action for p in steppers] == ["set", "set", "set", "set", ""]                          # idle kick is at 0: no "-"
    low_placed, _ = pg.layout(editor("world", row(state="stopped", players=[], settings={**SETTINGS, "view-distance": "2"})))
    assert next(p for p in low_placed if p.block.label == "View distance").regions[0].action == ""               # the dimmed button swallows the tap


def test_settings_that_need_a_restart_say_so_only_while_the_server_runs():
    running = rows_of(editor("world"))
    assert "View distance *" in running and "Max players *" in running and "Kick if idle (minutes)" in running      # the last has a live command
    button = editor("world")[-1].buttons[0]                                            # ... and the footnote is a button that restarts it
    assert (editor("world")[-1].kind, button.label, button.action, button.arg, button.enabled) == (
        "buttons", "Restart to apply * changes", "restart", "main", True)
    assert not editor("world", busy="backing up")[-1].buttons[0].enabled and not editor("world", countdown="stop")[-1].buttons[0].enabled
    assert editor("access")[-1].kind == "hint" and "at once" in editor("access")[-1].label    # nothing starred there: no button
    by = rows_of(editor("play"))
    assert "Difficulty" in by and "Difficulty *" not in by and "Game mode" in by      # these two can be applied at once
    assert "Max memory (GB) *" in rows_of(editor("auto")) and "Memory cleanup *" in rows_of(editor("auto"))
    assert "Restart after a crash" in rows_of(editor("auto"))                         # saved at once, no star
    stopped = editor("world", state="stopped", players=[])
    assert not any(b.label.endswith(" *") for b in stopped if b.kind != "hint") and "when the world starts" in stopped[-1].label


def test_what_could_lock_players_out_is_shown_but_never_editable():
    access = rows_of(editor("access", state="stopped", players=[]))
    assert access["Paid accounts only"].kind == "kv" and access["Paid accounts only"].value == "No"
    assert access["Server list message"].kind == "kv" and access["Whitelist"].kind == "toggle"
    assert "online-mode" not in pg.EDITABLE_KEYS and "motd" not in pg.EDITABLE_KEYS
    assert {"difficulty", "view-distance", "white-list", "ram_gb", "autobackup"} <= pg.EDITABLE_KEYS
    assert not {"server-port", "runtime", "online-mode", "enforce-whitelist"} & pg.EDITABLE_KEYS               # and nothing destructive
    for blocks in (editor(sub, state="stopped", players=[]) for sub in pg.SERVER_SUBS):
        for b in blocks:
            for bt in b.buttons:
                if bt.action == "set":
                    assert bt.arg.split("\t")[1] in pg.EDITABLE_KEYS                                          # every tap is on the list


def test_a_setting_the_version_does_not_have_is_left_out_and_an_empty_editor_explains():
    partial = row(state="stopped", players=[], settings={"difficulty": "easy"})
    assert list(rows_of(editor("play", partial))) == ["Difficulty"]
    blank = editor("world", row(state="stopped", players=[], settings={}))
    assert [b.kind for b in blank] == ["tabs", "note"] and blank[1].label == "Start the world once"
    assert pg.build_page("settings", snap(), None)[0].label == "No worlds yet"
    assert editor("nonsense", state="stopped", players=[])[0].buttons[0].primary                                # an unknown tab opens the first


def test_every_part_of_the_editor_fits_and_is_ascii():
    for sub in pg.SERVER_SUBS:
        for state in ("running", "stopped"):
            blocks = editor(sub, state=state, players=[] if state == "stopped" else ["a"])
            placed, total = pg.layout(blocks)
            assert total <= pg.PAGE_H, (sub, state, total)
            assert all(32 <= ord(c) < 127 for text in text_of(blocks) for c in text.replace("\t", " ")), sub
    placed, _ = pg.layout(editor("play", state="stopped", players=[]))
    tabs = placed[0]
    assert len(tabs.regions) == 4 and all(r.action == "sub" for r in tabs.regions)
    assert pg.hit(placed, tabs.regions[2].x + 3, tabs.regions[2].y + 3).arg == "access"
    assert [len(lines) for _, _, lines in pg.cards(placed)] == [4] and pg.cards(placed)[0][0] >= tabs.h          # the rows share one card below the tabs


# ---------- layout and clicks ----------
def test_buttons_sit_at_the_bottom_and_a_disabled_one_swallows_the_click():
    placed, _ = pg.layout(pg.build_page("overview", snap(row()), "main"))
    last = placed[-1]
    assert last.block.kind == "buttons" and last.y + last.h == pg.PAGE_H
    stop, restart, backup = last.regions
    assert (stop.action, restart.action, backup.action) == ("stop", "restart", "backup")
    assert abs(backup.x + backup.w - pg.PAGE_W) < 0.01 and all(r.y == last.y + pg.BUTTON_TOP for r in last.regions)
    assert pg.hit(placed, stop.x + 5, stop.y + 5) == stop
    assert pg.hit(placed, stop.x + stop.w + 2, stop.y + 5) is None                       # the gap between buttons
    join = next(p for p in placed if p.block.label == "Address")
    assert pg.hit(placed, 10, join.y + 5) == pg.Region(0, join.y, pg.PAGE_W, join.h, "copy", f"{LAN}:25565")
    assert pg.hit(placed, 10, 1) is None
    placed, _ = pg.layout(pg.build_page("overview", snap(row(busy="backing up")), "main"))
    stop = placed[-1].regions[0]
    assert pg.hit(placed, stop.x + 5, stop.y + 5).action == ""                           # found, but does nothing: one operation at a time
    placed, _ = pg.layout(pg.build_page("overview", snap(row(state="stopped", players=[])), "main"))
    start, backup = placed[-1].regions
    assert (start.action, backup.action) == ("start", "backup") and abs(start.w - backup.w) < 0.01 and start.w > pg.PAGE_W / 2 - pg.BUTTON_GAP


# ---------- collecting ----------
class FakeSampler:
    def __init__(self, **per_server):
        self.per_server = per_server

    def server(self, s, with_game=True, sessions=None):
        return self.per_server.get(s.name) or ServerStats(name=s.name, state="stopped")

    def system(self):
        return system()


def running(name, **kw):
    base = dict(name=name, state="running", players=["Steve"], max_players=20, tps=20.0, mspt=2.0, ram_gb=3.0, ram_max_gb=8,
                cpu_percent=4.0, uptime_s=100)
    base.update(kw)
    return ServerStats(**base)


@pytest.fixture
def collector(monkeypatch):
    monkeypatch.setattr(core, "session_names", lambda: [])
    monkeypatch.setattr(menubar, "net_info", lambda: {"vpn_on": False})
    monkeypatch.setattr(menubar, "agent_state", lambda: "ok")

    def make(**per_server):
        c = menubar.Collector(FakeSampler(**per_server))
        c._maybe_slow = lambda now, force: None                                     # no side thread in tests
        c._slow = ({"vpn_on": False}, "ok", False, {})
        return c
    return make


@pytest.fixture
def quiet():
    """Route what the service functions say into the icon's own reporter, then put the old one back."""
    old = core._reporter
    core.set_reporter(menubar.QUIET)
    yield
    core.set_reporter(old)


def test_the_collector_reads_every_server_and_what_the_popover_needs(make_server, collector, wifi):
    s = make_server("pytest-a", props={"white-list": "true"})
    (s.dir / "ops.json").write_text(json.dumps([{"name": "Steve"}]))
    (s.dir / "whitelist.json").write_text(json.dumps([{"name": "Steve"}, {"name": "Alex"}]))
    s.backups_dir.mkdir(parents=True)
    (s.backups_dir / "world-20260101-000000.zip").write_bytes(b"x")
    make_server("pytest-b", port=25566)
    c = collector(**{"pytest-a": running("pytest-a")})
    got = c.snapshot()
    a, b = got.row("pytest-a"), got.row("pytest-b")
    assert (a.state, a.players, a.ops, a.max_players, a.port, a.label) == ("running", ["Steve"], ["Steve"], 20, 25565, "26.3 Fabric")
    assert got.prefs == menubar.prefs()
    assert a.whitelist == "on, 2 players" and a.backups == 1 and a.last_backup is not None and a.last_backup < 60
    assert b.state == "stopped" and b.ops == [] and b.last_backup is None
    assert a.addresses == [("This Mac", "localhost:25565"), ("Wi-Fi", f"{LAN}:25565")]
    assert got.system.cpu_percent == 12.0 and got.agent == "ok" and got.net == {"vpn_on": False}


def test_the_collector_reads_the_editable_settings_and_the_access_counts(make_server, collector, wifi):
    s = make_server("pytest-a", props={"difficulty": "hard", "view-distance": "12"}, autostart=True, ram_gb=6)
    (s.dir / "ops.json").write_text(json.dumps([{"name": "Steve"}, {"name": "Alex"}]))
    (s.dir / "banned-players.json").write_text(json.dumps([{"name": "Griefer"}]))
    got = collector().snapshot().row("pytest-a")
    assert got.ops_count == 2 and got.banned_count == 1
    assert got.settings["difficulty"] == "hard" and got.settings["view-distance"] == "12"          # from server.properties
    assert got.settings["autostart"] == "true" and got.settings["ram_gb"] == "6"                   # from instance.json
    assert "gamemode" not in got.settings and "motd" not in got.settings                          # this server's file doesn't have them
    assert set(got.settings) <= pg.EDITABLE_KEYS | set(pg.READ_ONLY)


def test_the_last_hour_comes_from_the_end_of_the_metrics_file(make_server):
    make_server("pytest-a")
    now = time.time()
    for i in range(60):
        metrics.append({"ts": now - 3600 + i * 60 + 5, "sys": {"cpu": float(i), "ram": 50.0, "net": 1.0},
                        "servers": {"pytest-a": {"cpu": 1.0, "ram": 1.0, "mspt": 3.0, "players": i % 4}}})
    h = menubar.history()
    assert 1 < len(h["cpu"]) <= 30 and h["cpu"][-1] > h["cpu"][0] and set(h["servers"]["pytest-a"]) == {"players", "mspt"}
    assert h["servers"]["pytest-a"]["mspt"][-1] == 3.0 and len(h["servers"]["pytest-a"]["players"]) > 1
    assert menubar.history() == h                                                                  # reading it changes nothing
    # only the end of the file is read: a long history costs no more than an hour of it
    with open(metrics.path(), "a") as f:
        for i in range(3000):
            f.write(json.dumps({"ts": now - 86400 * 20 + i, "sys": {"cpu": 99.0}, "servers": {}}) + "\n")
    big = metrics.path().stat().st_size
    rows = metrics.tail(3600, now=now, max_bytes=20_000)
    assert big > 20_000 and all(r["ts"] >= now - 3600 for r in rows)                                 # (the old rows come after the hour in the file)
    assert metrics.tail(3600, now=now) == metrics.load(3600, now)                                  # with room to spare it is the same answer
    assert metrics.series("sys", "cpu", 3600, points=30, now=now, rows=metrics.tail(3600, now=now)) == \
        metrics.series("sys", "cpu", 3600, points=30, now=now)


def test_a_server_that_vanishes_mid_sample_is_skipped(make_server, collector, monkeypatch):
    make_server("pytest-a")
    make_server("pytest-b", port=25566)
    c = collector()
    real = c.row

    def flaky(s, names):
        if s.name == "pytest-a":
            raise FileNotFoundError("renamed")
        return real(s, names)
    monkeypatch.setattr(c, "row", flaky)
    assert [r.name for r in c.snapshot().rows] == ["pytest-b"]


def test_a_countdown_and_a_busy_server_show_up(make_server, collector):
    s = make_server("pytest-a")
    countdown.schedule(s, "restart", "5m", spawn=False)
    got = collector(**{"pytest-a": running("pytest-a")}).snapshot().row("pytest-a")
    assert got.countdown == "restart" and 290 < got.countdown_left <= 300
    held, release = threading.Event(), threading.Event()

    def hold():                                                   # another thread (or process) holds it: the same thread never sees itself busy
        with s.op_lock("backing up"):
            held.set()
            release.wait(5)
    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert held.wait(5)
        assert collector().snapshot().row("pytest-a").busy == "backing up"
    finally:
        release.set()
        worker.join()
    assert collector().snapshot().row("pytest-a").busy is None


def test_hidden_mode_never_puts_the_wifi_address_on_any_page(make_server, collector, wifi, monkeypatch):
    make_server("pytest-a")
    monkeypatch.setattr(vpn, "enabled", lambda: True)
    monkeypatch.setattr(vpn, "forward_server", lambda: "pytest-a")
    monkeypatch.setattr(vpn, "public_address", lambda live=False: "203.0.113.2:49333")
    c = collector(**{"pytest-a": running("pytest-a")})

    def everything():
        s = c.snapshot()
        s.net = dict(FULL_NET, forward_server="pytest-a")
        out = []
        for page in pg.PAGES:
            blocks = pg.build_page(page, s, "pytest-a")
            out += text_of(blocks)
            out += [r.arg for p in pg.layout(blocks)[0] for r in p.regions]
        return out
    default = everything()
    assert any(LAN in t for t in default), "the scan must be able to see the address in the default mode, or it proves nothing"
    core.save_setting("share_mode", "hidden")
    hidden = everything()
    assert not any(LAN in t for t in hidden) and any("203.0.113.2:49333" in t for t in hidden)


def test_the_network_facts_come_from_the_same_calls_the_dashboard_uses(monkeypatch):
    monkeypatch.setattr(vpn, "enabled", lambda: True)
    monkeypatch.setattr(vpn, "forward_server", lambda: "main")
    monkeypatch.setattr(share, "mode", lambda: "hidden")
    monkeypatch.setattr(platform, "vpn_active", lambda: True)
    monkeypatch.setattr(platform, "proton_allows_lan", lambda: False)
    monkeypatch.setattr(dk, "available", lambda: True)
    status = {"containers": {vpn.VPN: "running", vpn.FORWARD: "running"}, "vpn_health": "healthy", "port": 49333, "proxy_up": True,
              "exit": "Amsterdam, NL (203.0.113.2)", "public": "203.0.113.2:49333"}
    monkeypatch.setattr(vpn, "status", lambda: status)
    monkeypatch.setattr(vpn, "last_latency", lambda address=None: {"ms": 84.0, "age": 5})
    n = menubar.net_info()
    assert (n["tunnel"], n["port"], n["exit"], n["latency"], n["forward_state"]) == ("ok", 49333, "Amsterdam, NL", 84.0, "running")
    assert n["proton_lan"] is False and n["docker"] is True and n["share_mode"] == "hidden"
    status.update(vpn_health="unhealthy", exit="203.0.113.2")
    n = menubar.net_info()
    assert n["tunnel"] == "connecting" and n["exit"] is None                               # a bare address is no place
    status["containers"][vpn.VPN] = "exited"
    assert menubar.net_info()["tunnel"] == "down"
    monkeypatch.setattr(dk, "available", lambda: False)
    assert menubar.net_info()["tunnel"] == "down" and menubar.net_info()["docker"] is False
    monkeypatch.setattr(vpn, "enabled", lambda: False)
    assert menubar.net_info()["tunnel"] is None


def test_docker_and_the_agent_are_asked_off_the_main_path(monkeypatch):
    monkeypatch.setattr(core, "session_names", lambda: [])
    asked = []
    monkeypatch.setattr(menubar, "net_info", lambda: asked.append(1) or {"vpn_on": True, "tunnel": "ok"})
    monkeypatch.setattr(menubar, "agent_state", lambda: "down")
    c = menubar.Collector(FakeSampler())
    assert c.snapshot(now=0.0, force_slow=True) is not None                            # never waits for the side thread
    for _ in range(300):
        if not c._slow_busy:
            break
        time.sleep(0.01)
    second = c.snapshot(now=1.0)
    assert (second.net, second.agent) == ({"vpn_on": True, "tunnel": "ok"}, "down")
    c.snapshot(now=2.0)
    assert len(asked) == 1 and c._slow_at == 0.0                                       # not asked again before POLL_SLOW
    c.snapshot(now=menubar.POLL_SLOW + 1)
    for _ in range(300):
        if len(asked) == 2 and not c._slow_busy:
            break
        time.sleep(0.01)
    assert len(asked) == 2


# ---------- the buttons ----------
def test_each_button_calls_the_function_the_command_line_calls(make_server, monkeypatch, quiet):
    s = make_server("pytest-a")
    calls = []
    for name in ("start", "stop", "restart"):
        monkeypatch.setattr(servers, name, lambda srv, _n=name: (calls.append((_n, srv.name)), core.ok(f"{srv.name} {_n} ok")))
    monkeypatch.setattr(backups, "make_backup", lambda srv: calls.append(("backup", srv.name)) or core.ok("backed up"))
    monkeypatch.setattr(backups, "prune", lambda srv, keep, quiet=False: calls.append(("prune", keep)))
    monkeypatch.setattr(countdown, "cancel", lambda srv: calls.append(("cancel", srv.name)))
    assert menubar.perform("start", "pytest-a") == "pytest-a start ok"
    assert menubar.perform("stop", "pytest-a") == "pytest-a stop ok"
    assert menubar.perform("restart", "pytest-a") == "pytest-a restart ok"
    assert menubar.perform("backup", "pytest-a") == "backed up"
    assert menubar.perform("cancel", "pytest-a") == "pytest-a: cancel done."
    assert calls == [("start", "pytest-a"), ("stop", "pytest-a"), ("restart", "pytest-a"), ("backup", "pytest-a"),
                     ("prune", s.inst.backup_keep), ("cancel", "pytest-a")]


def test_warning_players_uses_a_countdown_instead_of_stopping_at_once(make_server, monkeypatch):
    make_server("pytest-a")
    scheduled = []
    monkeypatch.setattr(countdown, "schedule", lambda s, action, delay: scheduled.append((s.name, action, delay)))
    monkeypatch.setattr(servers, "stop", lambda s: pytest.fail("must wait for the countdown"))
    monkeypatch.setattr(servers, "restart", lambda s: pytest.fail("must wait for the countdown"))
    menubar.perform("stop", "pytest-a", "warn")
    menubar.perform("restart", "pytest-a", "warn")
    assert scheduled == [("pytest-a", "stop", "1m"), ("pytest-a", "restart", "1m")]


def test_a_button_never_raises(make_server, monkeypatch):
    make_server("pytest-a")

    def refuse(s):
        raise Fail("Port 25565 is in use by another program.")
    monkeypatch.setattr(servers, "start", refuse)
    assert menubar.perform("start", "pytest-a") == "Port 25565 is in use by another program."
    assert "No server named 'nope'" in menubar.perform("start", "nope")
    monkeypatch.setattr(servers, "start", lambda s: 1 / 0)
    assert "ZeroDivisionError" in menubar.perform("start", "pytest-a")                     # logged, and a sentence for the user
    assert (core.ROOT / "logs" / "mc-errors.log").exists()
    assert "Unknown action" in menubar.perform("explode", "pytest-a")


def test_a_setting_is_saved_through_the_same_function_as_mc_set(make_server, monkeypatch, quiet):
    s = make_server("pytest-a", props={"difficulty": "easy"})
    message = menubar.perform("set", pg.set_arg("pytest-a", "difficulty", "hard"))
    assert s.prop("difficulty") == "hard" and "Difficulty = hard" in message and not isinstance(message, menubar.Failed)
    assert "Restart" not in message                                                                # it isn't running: saved for the next start
    monkeypatch.setattr(servers.Server, "up", lambda self, sessions=None: True)                    # running, and the console isn't answering yet
    monkeypatch.setattr(servers.Server, "accepting", lambda self: False)
    assert menubar.perform("set", pg.set_arg("pytest-a", "view-distance", "12")).endswith("Restart to apply.")
    assert s.prop("view-distance") == "12"
    assert "Back up on every stop = false" in menubar.perform("set", pg.set_arg("pytest-a", "autobackup", "false"))
    assert s.inst.autobackup is False and menubar.perform("set", pg.set_arg("pytest-a", "backup_keep", "9")).endswith("= 9")
    assert s.inst.backup_keep == 9


def test_a_setting_that_could_do_harm_or_makes_no_sense_is_refused(make_server, quiet):
    s = make_server("pytest-a", props={"online-mode": "false", "server-port": "25565"})
    for key, value in (("online-mode", "true"), ("server-port", "1234"), ("runtime", "docker"), ("motd", "hi"), ("nonsense", "1")):
        message = menubar.perform("set", pg.set_arg("pytest-a", key, value))
        assert isinstance(message, menubar.Failed) and "can't be changed from the menu bar" in message, key
    assert s.prop("online-mode") == "false" and s.prop("server-port") == "25565"                      # untouched
    assert isinstance(menubar.perform("set", pg.set_arg("pytest-a", "view-distance", "99")), menubar.Failed)   # out of range: the schema says no
    assert isinstance(menubar.perform("set", pg.set_arg("nope", "difficulty", "easy")), menubar.Failed)        # no such server
    assert isinstance(menubar.perform("set", "garbage"), menubar.Failed)


def test_the_invite_button_copies_the_same_message_the_dashboard_does_and_hidden_mode_stays_hidden(make_server, wifi, monkeypatch):
    s = make_server("pytest-a")
    copied = []
    monkeypatch.setattr(platform, "copy_to_clipboard", lambda text: copied.append(text) or True)
    assert menubar.perform("invite", "pytest-a") == "Invite for 'pytest-a' copied. Paste it to your friends."
    assert copied[-1] == network.invite(s) and LAN in copied[-1]
    core.save_setting("share_mode", "hidden")
    menubar.perform("invite", "pytest-a")
    assert LAN not in copied[-1] and copied[-1] == network.invite(s)


def test_a_setting_only_makes_a_notification_when_it_has_news(monkeypatch):
    notes = []
    monkeypatch.setattr(platform, "notify", lambda title, message: notes.append(message))
    cases = (("set", "main: Difficulty = hard", False), ("set", "main: View distance = 9 Restart to apply.", True),
             ("set", menubar.Failed("Port 25565 is in use."), True), ("backup", "main backed up", True), ("copy", "x", False))
    for action, message, expected in cases:
        notes.clear()
        monkeypatch.setattr(menubar, "perform", lambda a, b="", c="now", m=message: m)
        done = threading.Event()
        menubar.run_async(action, "x", done=lambda msg: done.set())
        assert done.wait(5)
        assert bool(notes) is expected, (action, message)


@pytest.mark.skipif(sys.platform == "win32", reason="the menu bar and its Terminal script are macOS-only")
def test_copy_and_dashboard_buttons(make_server, monkeypatch):
    make_server("pytest-a")
    copied, ran = [], []
    monkeypatch.setattr(platform, "copy_to_clipboard", lambda text: copied.append(text) or True)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: ran.append(args))
    assert menubar.perform("copy", "203.0.113.2:49333") == "" and copied == ["203.0.113.2:49333"]
    assert menubar.perform("dashboard", "pytest-a") == ""
    script = ran[0]
    assert script[0] == "osascript" and script[1] == "-e"
    assert script[-1].startswith('tell application "Terminal" to do script "') and script[-1].endswith("/mc -s pytest-a\"")


@pytest.mark.skipif(sys.platform == "win32", reason="the menu bar and its Terminal script are macOS-only")
def test_the_terminal_script_survives_a_folder_name_with_spaces_and_quotes(monkeypatch):
    monkeypatch.setattr(menubar, "ROOT", core.ROOT.parent / 'Minecraft "Local"')
    activate, run = menubar.terminal_script("main")
    assert activate == 'tell application "Terminal" to activate'
    assert run == 'tell application "Terminal" to do script "\'' + str(menubar.ROOT).replace('"', '\\"') + '/mc\' -s main"'
    assert menubar.terminal_script()[1].endswith("/mc'\"")


# ---------- when the icon lives ----------
def test_one_icon_at_a_time(monkeypatch):
    assert menubar.running_pid() is None
    first = menubar.acquire()
    try:
        assert first is not None and menubar.acquire() is None
        assert menubar.running_pid() == os.getpid()
    finally:
        first.close()
    assert menubar.running_pid() is None
    again = menubar.acquire()                                                                     # and it can be taken again once let go
    try:
        assert again is not None
    finally:
        again.close()


def test_the_vpn_alone_keeps_the_icon_and_shows_in_its_words_and_colour():
    stopped = row(state="stopped", players=[])
    for tunnel, expected in (("ok", True), ("connecting", True), ("checking", True), ("down", False), (None, False)):
        s = snap(stopped, net={"vpn_on": True, "tunnel": tunnel})
        assert menubar.alive(s) is expected, tunnel
    assert not menubar.alive(snap(stopped, net={"vpn_on": False}))                          # set up but not running: nothing to show
    both = snap(row(), net={"vpn_on": True, "tunnel": "ok"})
    assert pg.summary(both) == "main online | 2 players | internet ready"
    assert pg.summary(snap(stopped, net={"tunnel": "ok"})) == "Servers stopped | internet ready"
    assert pg.summary(snap(stopped, net={"tunnel": "connecting"})) == "Servers stopped | internet connecting"
    assert pg.summary(snap(stopped, net={"tunnel": "down"})) == "Everything is stopped"
    assert pg.level(snap(stopped, net={"tunnel": "ok"})) == "good" and pg.level(snap(stopped, net={"tunnel": "connecting"})) == "busy"
    assert pg.level(snap(stopped, net={"tunnel": "down"})) == "off"
    assert pg.level(snap(row(state="crashed", players=[]), net={"tunnel": "ok"})) == "bad"      # a problem still wins
    assert menubar.quit_at(100.0, 0.0) == 100.0 + menubar.LINGER                              # and it leaves 20 s after both are off


def test_the_icon_leaves_after_the_last_server_but_not_in_a_restart_gap_or_a_crash():
    assert menubar.alive(snap(row())) and menubar.alive(snap(row(state="starting"))) and menubar.alive(snap(row(state="crashed")))
    assert menubar.alive(snap(row(state="stopped", countdown="stop"))) and menubar.alive(snap(row(state="stopped", busy="stopping")))
    assert not menubar.alive(snap(row(state="stopped"), row("b", state="stopped"))) and not menubar.alive(snap())
    started, last = 100.0, 100.0
    assert menubar.quit_at(last, started) == started + menubar.FIRST_GRACE                # a fresh icon waits for its server
    last = 500.0
    assert menubar.quit_at(last, started) == last + menubar.LINGER                         # 20 s after the last server stopped
    assert menubar.quit_at(last + 5, started) > menubar.quit_at(last, started)             # a restart (up again) pushes it back


def test_ensure_running_only_shows_an_icon_when_it_should(monkeypatch):
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned.append((args, kw)))
    monkeypatch.delenv("MC_NO_MENUBAR")
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: True)
    assert menubar.ensure_running() is True
    args, kw = spawned[0]
    assert args[1:] == ["-m", "mcctl", "menubar", "run"] and kw["start_new_session"] and kw["cwd"] == core.ROOT
    assert menubar.ensure_running(stay=True) and spawned[1][0][-1] == "--stay"
    for reason, undo in (("not a Mac", lambda: monkeypatch.setattr(platform, "IS_MAC", False)),
                         ("no PyObjC", lambda: monkeypatch.setattr(menubar, "available", lambda: False))):
        before = len(spawned)
        undo()
        assert menubar.ensure_running() is False and len(spawned) == before, reason
        monkeypatch.setattr(platform, "IS_MAC", True)
        monkeypatch.setattr(menubar, "available", lambda: True)
    core.save_setting("menubar", False)                                                     # `mc menubar off`
    before = len(spawned)
    assert menubar.ensure_running() is False and menubar.ensure_running(force=True) is True and len(spawned) == before + 1
    core.save_setting("menubar", True)
    monkeypatch.setenv("MC_NO_MENUBAR", "1")
    assert menubar.ensure_running(force=True) is False
    monkeypatch.delenv("MC_NO_MENUBAR")
    lock = menubar.acquire()                                                                  # already showing: nothing to start
    try:
        before = len(spawned)
        assert menubar.ensure_running() is False and len(spawned) == before
    finally:
        lock.close()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: 1 / 0)
    assert menubar.ensure_running() is False                                                  # a failure never reaches the server start


def test_starting_the_vpn_brings_the_icon_up_too(make_server, monkeypatch):
    make_server("a", port=25565)
    vpn.setup("A" * 43 + "=")
    shown = []
    monkeypatch.setattr(menubar, "ensure_running", lambda *a, **k: shown.append(True))
    monkeypatch.setattr(dk, "require", lambda: None)
    monkeypatch.setattr(dk, "ensure_network", lambda: None)
    monkeypatch.setattr(dk, "pull", lambda image, say=None: None)
    monkeypatch.setattr(dk, "refresh", lambda image, say=None: None)
    monkeypatch.setattr(dk, "remove", lambda name: None)
    monkeypatch.setattr(dk, "host_gateway_ip", lambda: "192.168.65.254")
    monkeypatch.setattr(dk, "run", lambda *a: None)
    monkeypatch.setattr(dk, "available", lambda: False)
    vpn.start(wait=False)
    assert shown == [True]


def test_mc_menubar_is_happy_with_only_the_vpn_running(make_server, monkeypatch, capsys):
    make_server("pytest-a")
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: True)
    monkeypatch.setattr(servers.Server, "up", lambda self, sessions=None: False)
    started = []
    monkeypatch.setattr(menubar, "ensure_running", lambda stay=False, force=False: started.append(force) or True)
    monkeypatch.setattr(menubar.time, "sleep", lambda s: None)
    monkeypatch.setattr(menubar, "running_pid", lambda: None)
    monkeypatch.setattr(menubar, "vpn_running", lambda: False)
    core.save_setting("menubar_stay", False)
    menubar.start()
    assert started == [] and "No server or VPN is on" in capsys.readouterr().out            # neither: it explains instead of flashing by
    monkeypatch.setattr(menubar, "vpn_running", lambda: True)
    calls = iter([None, 4242])
    monkeypatch.setattr(menubar, "running_pid", lambda: next(calls))
    menubar.start()
    assert started == [True] and "started (pid 4242)" in capsys.readouterr().out


def test_status_says_where_the_icon_put_itself_and_what_went_wrong(monkeypatch, capsys):
    assert menubar.status() is False and "is not running" in capsys.readouterr().out
    menubar.LOG.parent.mkdir(exist_ok=True)
    menubar.LOG.write_text("menubar: started pid=1\nTraceback (most recent call last):\nValueError: boom\n"
                           "menubar: status item visible=True window_visible=True x=1130 y=980 w=36 h=24 screen_w=1512 pid=1\n")
    lock = menubar.acquire()
    try:
        assert menubar.status() is True
        out = capsys.readouterr().out
        assert f"Running: pid {os.getpid()}" in out and "x=1130" in out and "screen_w=1512" in out
        assert "ValueError: boom" in out and "errors land here" in out                         # the other lines, where a traceback shows
        menubar.LOG.write_text("old log without position lines\n")
        menubar.status()
        assert "run: mc menubar restart" in capsys.readouterr().out                           # an icon from before the update says so
    finally:
        lock.close()


REAL_LINES = [
    "menubar: started pid=70970 stay=True python=/home/me/mc/.venv/bin/python3.14",
    "menubar: status item visible=True window_visible=True x=0 y=0 w=34 h=0 screen_w=1728 drawn=1 draw_errors=0 pid=70970",
    "menubar: status item visible=True window_visible=True x=991 y=1084 w=34 h=33 screen_w=1728 drawn=4 draw_errors=0 pid=70970"]


def test_the_verdict_puts_the_position_line_in_plain_words():
    assert menubar.position_verdict(REAL_LINES).startswith("The icon is on screen at x=991 of 1728, in the top bar, and was drawn 4 time(s)")
    assert menubar.position_verdict(REAL_LINES[:2]) is None and menubar.position_verdict([]) is None       # nothing laid out yet
    line = "menubar: status item visible=True window_visible=True x=991 y=1084 w=34 h=33 screen_w=1728 drawn=4 draw_errors=0 pid=1"
    assert "just right of the notch" in menubar.position_verdict([line + " notch_right=957 behind_notch=no"])
    assert "behind the notch (x=900, the visible part starts at 957)" in menubar.position_verdict(
        [line.replace("x=991", "x=900") + " notch_right=957 behind_notch=yes"])
    assert "switched off" in menubar.position_verdict([line.replace("visible=True", "visible=False", 1)])
    assert "hidden or clipped" in menubar.position_verdict([line.replace("drawn=4", "drawn=0")])
    assert "drawing code failed 2 time(s)" in menubar.position_verdict([line.replace("draw_errors=0", "draw_errors=2")])
    assert menubar.position_verdict(["menubar: status item garbage"]) is None
    assert menubar.position_verdict([line.replace(" x=991", "")]) is None                                   # a line from an older version


def test_status_gives_the_verdict_and_hides_the_noise_macos_prints(monkeypatch, capsys):
    menubar.LOG.parent.mkdir(exist_ok=True)
    menubar.LOG.write_text("\n".join(REAL_LINES + [
        "2026-10-08 18:12:40.519 Python[66040:6141052] Task policy set failed: 4 ((os/kern) invalid argument)",
        "Traceback (most recent call last):", "ValueError: a real problem"]) + "\n")
    lock = menubar.acquire()
    try:
        menubar.status()
    finally:
        lock.close()
    out = capsys.readouterr().out
    assert "Verdict: The icon is on screen at x=991 of 1728" in out
    assert "Task policy set failed" not in out and "ValueError: a real problem" in out                    # the noise is gone, a real error stays


def test_the_icon_says_whether_it_is_behind_the_notch(cocoa):
    ctl = cocoa.McController.alloc().init()
    frame = types.SimpleNamespace(origin=types.SimpleNamespace(x=991.0))

    def screen(area_x, area_w):
        return types.SimpleNamespace(auxiliaryTopRightArea=lambda: types.SimpleNamespace(
            origin=types.SimpleNamespace(x=area_x), size=types.SimpleNamespace(width=area_w)))
    window = lambda area_x, area_w: types.SimpleNamespace(screen=lambda: screen(area_x, area_w))
    assert ctl.notch_note(window(957.0, 771.0), frame) == " notch_right=957 behind_notch=no"
    assert ctl.notch_note(window(1100.0, 628.0), frame) == " notch_right=1100 behind_notch=yes"        # the visible part starts to its right
    assert ctl.notch_note(window(0.0, 0.0), frame) == ""                                                  # a Mac with no notch: nothing to say
    assert ctl.notch_note(types.SimpleNamespace(screen=lambda: object()), frame) == ""                    # older macOS: nothing either


def test_restart_stops_waits_for_the_old_one_and_starts_again(monkeypatch):
    order = []
    pids = iter([4242, 4242, None])
    monkeypatch.setattr(menubar, "stop", lambda: order.append("stop") or True)
    monkeypatch.setattr(menubar, "running_pid", lambda: next(pids))
    monkeypatch.setattr(menubar, "start", lambda stay=False: order.append(("start", stay)))
    monkeypatch.setattr(menubar.time, "sleep", lambda s: order.append("wait"))
    menubar.restart(stay=True)
    assert order == ["stop", "wait", "wait", ("start", True)]                                   # it waited until the old lock was gone


def test_already_running_names_the_pid_and_what_to_try(make_server, monkeypatch, capsys):
    make_server("pytest-a")
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: True)
    lock = menubar.acquire()
    try:
        menubar.start()
    finally:
        lock.close()
    out = capsys.readouterr().out
    assert f"already running (pid {os.getpid()})" in out and "mc menubar status" in out and "mc menubar restart" in out
    assert "Allow in the Menu Bar" in out


def test_vpn_running_asks_docker_and_never_fails(monkeypatch):
    monkeypatch.setattr(vpn, "enabled", lambda: True)
    monkeypatch.setattr(dk, "available", lambda: True)
    state = {"v": "running"}
    monkeypatch.setattr(dk, "state", lambda name: state["v"] if name == vpn.VPN else "missing")
    assert menubar.vpn_running() is True
    state["v"] = "exited"
    assert menubar.vpn_running() is False
    monkeypatch.setattr(dk, "available", lambda: False)                                      # Docker not running at all
    assert not menubar.vpn_running()
    monkeypatch.setattr(dk, "available", lambda: 1 / 0)                                      # and an odd answer is just "no"
    assert menubar.vpn_running() is False
    monkeypatch.setattr(vpn, "enabled", lambda: False)                                       # never set up
    assert not menubar.vpn_running()


def test_a_server_start_brings_the_icon_up(make_server, monkeypatch):
    s = make_server("pytest-a", runtime="docker")
    shown = []
    monkeypatch.setattr(menubar, "ensure_running", lambda *a, **k: shown.append(True))
    monkeypatch.setattr(servers, "launch_container", lambda srv: None)
    monkeypatch.setattr(servers, "port_open", lambda *a, **k: False)
    monkeypatch.setattr(dk, "state", lambda name: "missing")
    servers.start(s, wait=False)
    assert shown == [True] and s.inst.desired == "running"


def test_a_server_that_is_already_running_gets_its_icon_too(make_server, monkeypatch):
    s = make_server("pytest-a", runtime="docker")
    shown = []
    monkeypatch.setattr(menubar, "ensure_running", lambda *a, **k: shown.append(True))
    monkeypatch.setattr(dk, "state", lambda name: "running")                       # started before the icon existed
    servers.start(s, wait=False)
    assert shown == [True]


def test_mc_menubar_says_so_when_the_icon_dies_right_after_starting(make_server, monkeypatch, capsys):
    make_server("pytest-a")
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: True)
    monkeypatch.setattr(menubar, "ensure_running", lambda stay=False, force=False: True)
    monkeypatch.setattr(menubar.time, "sleep", lambda s: None)
    monkeypatch.setattr(servers.Server, "up", lambda self, sessions=None: True)
    menubar.LOG.parent.mkdir(exist_ok=True)
    menubar.LOG.write_text("noise\n" * 30 + "AttributeError: nope\n")
    with pytest.raises(Fail, match="stopped right after it started"):
        menubar.start()
    out = capsys.readouterr().out
    assert "AttributeError: nope" in out and out.count("noise") == 11                  # the last 12 lines of its log, nothing more
    calls = iter([None, 4242])                                                        # not showing yet, then still there a moment later
    monkeypatch.setattr(menubar, "running_pid", lambda: next(calls))
    menubar.start()
    out = capsys.readouterr().out
    assert "started (pid 4242)" in out and "Can't see it?" in out and "Allow in the Menu Bar" in out


def test_stop_takes_away_the_icon_but_never_a_stranger(monkeypatch):
    assert menubar.stop() is False
    lock = menubar.acquire()
    killed = []

    class Proc:
        def __init__(self, pid, cmd):
            self.cmd = cmd

        def cmdline(self):
            return self.cmd

        def terminate(self):
            killed.append(True)
    try:
        monkeypatch.setattr(psutil, "Process", lambda pid: Proc(pid, ["python", "-m", "somebody", "else"]))
        assert menubar.stop() is False and killed == []                                       # a reused pid
        monkeypatch.setattr(psutil, "Process", lambda pid: Proc(pid, ["python", "-m", "mcctl", "menubar", "run"]))
        assert menubar.stop() is True and killed == [True]
    finally:
        lock.close()


def test_the_command_line_switches_and_starts_the_icon(monkeypatch):
    runner = CliRunner()
    started = []
    monkeypatch.setattr(menubar, "start", lambda stay=False: started.append(stay))
    assert runner.invoke(cli.app, ["menubar"]).exit_code == 0 and runner.invoke(cli.app, ["menubar", "--stay"]).exit_code == 0
    assert started == [False, True]
    assert "show up whenever" in runner.invoke(cli.app, ["menubar", "on"]).output and core.setting("menubar") is True
    monkeypatch.setattr(menubar, "stop", lambda: True)
    assert runner.invoke(cli.app, ["menubar", "off"]).exit_code == 0 and core.setting("menubar") is False
    assert "stopped" in runner.invoke(cli.app, ["menubar", "stop"]).output
    monkeypatch.setattr(platform, "IS_MAC", False)                                          # never start a real icon from a test
    result = runner.invoke(cli.app, ["menubar", "run"])
    assert isinstance(result.exception, Fail) and "macOS only" in str(result.exception)


# ---------- the Cocoa layer, against a stand-in ----------
class Rec:
    """Records every method called on it and hands back another Rec: enough Cocoa to run the controller's own logic."""
    calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kw):
            Rec.calls.append((name, args))
            return Rec()
        return call


class Base(Rec):
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def initWithFrame_(self, frame):
        return self


@pytest.fixture
def cocoa(monkeypatch):
    classes = {"NSAlert", "NSAppearance", "NSBitmapImageRep", "NSWindow", "NSApplication", "NSAttributedString", "NSBezierPath", "NSButton", "NSColor", "NSCursor", "NSEvent", "NSFont", "NSImage",
               "NSImageSymbolConfiguration", "NSMenu", "NSMenuItem", "NSMutableParagraphStyle", "NSPopUpButton", "NSPopover",
               "NSSegmentedControl", "NSStatusBar", "NSTextField", "NSTrackingArea", "NSViewController"}
    def appkit_name(name):
        if name in ("NSView", "NSAccessibilityElement"):
            return Base
        if name in classes:
            return Rec()
        if name.startswith("NS"):
            return 1                                                                       # every other NS name is a constant
        raise AttributeError(name)
    appkit = types.ModuleType("AppKit")
    appkit.__getattr__ = appkit_name
    foundation = types.ModuleType("Foundation")
    foundation.NSObject, foundation.NSMakeRect, foundation.NSMakePoint = Base, lambda *a: a, lambda *a: a
    foundation.NSNotificationCenter = Rec()
    foundation.NSZeroRect = (0, 0, 0, 0)
    later = []
    helper = types.ModuleType("PyObjCTools.AppHelper")
    helper.callAfter = lambda fn, *a: fn(*a)
    helper.callLater = lambda delay, fn, *a: later.append((delay, fn))
    helper.runEventLoop = lambda **kw: None
    package = types.ModuleType("PyObjCTools")
    package.AppHelper = helper
    for name, module in (("AppKit", appkit), ("Foundation", foundation), ("PyObjCTools", package), ("PyObjCTools.AppHelper", helper),
                         ("objc", types.SimpleNamespace(python_method=lambda f: f))):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "mcctl.menubar_mac", raising=False)
    Rec.calls = []
    module = importlib.import_module("mcctl.menubar_mac")
    module.later = later
    yield module
    sys.modules.pop("mcctl.menubar_mac", None)


class Idle:
    """A poller that never polls."""
    open = hurry = False

    def __init__(self, *a):
        pass

    def start(self):
        pass

    def wake(self):
        Rec.calls.append(("woken", ()))

    def halt(self):
        Rec.calls.append(("halted", ()))


def controller(cocoa, monkeypatch, *rows, **kw):
    """A set-up controller showing these worlds, whose buttons only write down what was asked."""
    monkeypatch.setattr(cocoa, "Poller", Idle)
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    ran, answers = [], []

    def run_async(action, arg="", how="now", done=None):
        ran.append((action, arg, how))
        answers.append(done)
    monkeypatch.setattr(menubar, "run_async", run_async)
    ctl = cocoa.McController.alloc().init()
    ctl.setup(None, False)
    ctl.show_popover()
    ctl.deliver(snap(*rows, **kw))
    ctl.ran, ctl.answers = ran, answers
    return ctl


def click(ctl, action, arg=None):
    """Click the first region that does this, wherever it is showing."""
    for view in (ctl.header, ctl.pageview, ctl.footer):
        for r in view.regions():
            if r.action == action and (arg is None or r.arg == arg):
                return ctl.clicked(r)
    raise AssertionError(f"nothing showing does {action} {arg or ''}")


def page_words(ctl):
    return [b.label for p in ctl.pageview.placed for b in p.block.buttons]


def messages(ctl):
    return [(p.block.label, p.block.level) for p in ctl.pageview.placed if p.block.kind == "message"]


def test_the_cocoa_layer_follows_the_snapshot_and_routes_clicks(cocoa, monkeypatch):
    monkeypatch.setattr(cocoa, "Poller", Idle)
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    ran, copied = [], []
    monkeypatch.setattr(menubar, "run_async", lambda action, arg="", how="now", done=None: ran.append((action, arg, how)))
    monkeypatch.setattr(platform, "copy_to_clipboard", lambda t: copied.append(t))
    ctl = cocoa.McController.alloc().init()
    ctl.setup(None, False)
    assert any(name == "setImage_" for name, _ in Rec.calls)                                       # the grass block, before any data

    Rec.calls.clear()
    ctl.deliver(snap(row()))
    names = [n for n, _ in Rec.calls]
    assert ("setToolTip_", ("Minecraft Local: main online | 2 players",)) in Rec.calls
    assert "setAttributedTitle_" in names and "setImage_" in names                                 # the "2" and a green dot
    ctl.show_popover()
    assert (ctl.header.world, ctl.header.word, ctl.header.lv) == ("main", "Online", "good")
    assert [p.block.kind for p in ctl.pageview.placed][0] == "hero" and ctl.pageview.placed[-1].block.kind == "buttons"
    Rec.calls.clear()
    ctl.deliver(snap(row()))
    assert "setImage_" not in [n for n, _ in Rec.calls]                                            # unchanged icon is not redrawn
    ctl.deliver(snap(row(state="crashed", players=[])))
    assert ctl.last_icon == ("bad", "")

    two = (row(), row("modded", state="stopped", players=[]))
    ctl.snap = snap(*two, net=dict(FULL_NET))
    ctl.show_popover()
    click(ctl, "page", "more")
    click(ctl, "sub", "internet")
    assert ctl.page == "more" and any(p.block.label == "Forwarded port" for p in ctl.pageview.placed)
    Rec.calls.clear()
    click(ctl, "worlds")                                                                           # the picker opens the list
    assert ctl.list_open and [p.block.label for p in ctl.pageview.placed if p.block.kind == "world"] == ["main", "modded"]
    assert [r.action for r in ctl.header.regions()] == ["worlds"]
    assert ("setFrame_", ((pg.PAGE_X, pg.LIST_Y, pg.PAGE_W, pg.LIST_H),)) in Rec.calls
    Rec.calls.clear()
    click(ctl, "world", "modded")                                                                  # choosing one closes it
    assert ctl.server == "modded" and not ctl.list_open and ctl.header.world == "modded" and ctl.footer.server == "modded"
    assert ("setFrame_", ((pg.PAGE_X, pg.PAGE_Y, pg.PAGE_W, pg.PAGE_H),)) in Rec.calls
    click(ctl, "page", "players")
    assert ctl.page == "players"
    click(ctl, "page", "settings")
    assert ctl.pageview.placed[0].block.kind == "tabs"
    click(ctl, "worlds")
    click(ctl, "world", "main")
    click(ctl, "sub", "world")
    assert ctl.sub == "world" and ctl.more == "internet"                                           # each tab remembers its own
    click(ctl, "set", pg.set_arg("main", "view-distance", 9))                                      # a stepper: shown at once, saved off-thread
    assert ctl.snap.row("main").settings["view-distance"] == "9" and ran[-1] == ("set", "main\tview-distance\t9", "now")
    assert any(p.block.label.startswith("View distance") and p.block.value == "9" for p in ctl.pageview.placed)
    click(ctl, "page", "players")
    click(ctl, "invite", "main")
    assert ran[-1] == ("invite", "main", "now")
    ran.clear()
    click(ctl, "page", "more")
    click(ctl, "sub", "menubar")
    assert [b.block.tag for b in ctl.pageview.placed if b.block.kind == "toggle"] == ["menubar_count", "menubar", "menubar_stay", "cats"]
    click(ctl, "toggle", "cats")                                                                   # a toggle switch
    assert core.setting("cats") is False and ctl.snap.prefs["cats"] is False and ctl.luck is None
    assert [b.block.value for b in ctl.pageview.placed if b.block.kind == "toggle"] == ["on", "on", "on", "off"]
    click(ctl, "toggle", "menubar_count")
    assert ctl.last_icon[1] == ""                                                                  # the number beside the icon is gone
    left = []
    ctl.quit = lambda: left.append(True)
    click(ctl, "quit")
    assert left == [True]

    ctl.pending.clear()
    ran.clear()
    ctl.snap = snap(row())
    ctl.page = "overview"
    ctl.render_popover()
    click(ctl, "copy")
    assert copied == [f"{LAN}:25565"] and ctl.pageview.flash == f"{LAN}:25565" and cocoa.later[-1][0] == 1.2
    ctl.ask = lambda warning: "warn"
    click(ctl, "stop", "main")
    assert ran == [("stop", "main", "warn")]
    ctl.pending.clear()
    ctl.render_popover()
    ctl.ask = lambda warning: None                                                                # cancelled in the dialog
    click(ctl, "restart", "main")
    assert len(ran) == 1 and not ctl.pending
    monkeypatch.delenv("MC_NO_CAT", raising=False)
    ctl.show_popover()
    assert ctl.luck is None                                                                       # Cats were switched off above
    core.save_setting("cats", True)
    ctl.show_popover()
    assert 0.0 <= ctl.luck < 1.0 and ctl.poller.open                                              # a fresh roll each time it opens
    monkeypatch.setenv("MC_NO_CAT", "1")
    ctl.show_popover()
    assert ctl.luck is None                                                                       # `mc cat off` keeps them away here too
    ctl.pageview.pressed = None
    ctl.pageview.copied("x")
    ctl.pageview.clear_flash()
    assert ctl.pageview.flash is None


def test_the_popover_closes_when_you_click_anywhere_else(cocoa, monkeypatch):
    monkeypatch.setattr(cocoa, "Poller", type("P", (), {"__init__": lambda self, *a: None, "start": lambda self: None,
                                                        "wake": lambda self: None, "open": False}))
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    ctl = cocoa.McController.alloc().init()
    Rec.calls.clear()
    ctl.setup(None, False)
    assert any(name == "addObserver_selector_name_object_" and args[1] == "appResigned:" for name, args in Rec.calls)   # switching apps
    ctl.show_popover()
    added = [args for name, args in Rec.calls if name == "addGlobalMonitorForEventsMatchingMask_handler_"]
    assert len(added) == 1 and added[0][0] == 1 | 1 | 1                                         # left, right and other mouse buttons going down
    ctl.show_popover()
    assert len([1 for name, _ in Rec.calls if name == "addGlobalMonitorForEventsMatchingMask_handler_"]) == 1   # never two monitors
    Rec.calls.clear()
    added[0][1](None)                                                                           # AppKit calls the handler on a click elsewhere
    assert any(name == "performClose_" for name, _ in Rec.calls)
    ctl.appResigned_(None)
    assert len([1 for name, _ in Rec.calls if name == "performClose_"]) == 2
    ctl.popoverDidClose_(None)
    assert ctl.monitor is None and any(name == "removeMonitor_" for name, _ in Rec.calls)       # and the monitor goes with it
    ctl.popoverDidClose_(None)                                                                  # closing twice is harmless


def test_clicking_the_icon_while_it_is_open_closes_it_and_does_not_reopen_it(cocoa, monkeypatch):
    monkeypatch.setattr(cocoa, "NSApplication", types.SimpleNamespace(
        sharedApplication=lambda: types.SimpleNamespace(currentEvent=lambda: None)))
    ctl = cocoa.McController.alloc().init()
    opened, closed = [], []
    ctl.show_popover = lambda: opened.append(True)
    ctl.popover = types.SimpleNamespace(isShown=lambda: True, performClose_=lambda x: closed.append(True))
    ctl.toggle_(None)
    assert closed == [True] and opened == []                                                    # open -> a click on the icon closes it
    ctl.popover = types.SimpleNamespace(isShown=lambda: False)
    ctl.closed_at = cocoa.time.monotonic()                                                      # ... and the click that closed it must not reopen it
    ctl.toggle_(None)
    assert opened == []
    ctl.closed_at = cocoa.time.monotonic() - 5
    ctl.toggle_(None)
    assert opened == [True]


def test_the_drawing_handler_counts_what_it_did(cocoa, monkeypatch):
    handlers = []
    monkeypatch.setattr(cocoa, "NSImage", types.SimpleNamespace(
        imageWithSize_flipped_drawingHandler_=lambda size, flipped, handler: handlers.append(handler) or handler))
    cocoa._images.clear()
    cocoa.DRAW.update(ok=0, failed=0)
    monkeypatch.setattr(cocoa, "paint_cube", lambda *a: None)
    assert cocoa.cube_image("good", True, 18.0)(None) is True and cocoa.DRAW == {"ok": 1, "failed": 0}

    def boom(*a):
        raise ValueError("no")
    cocoa._images.clear()
    monkeypatch.setattr(cocoa, "paint_cube", boom)
    assert cocoa.cube_image("bad", True, 18.0)(None) is False                                  # AppKit is told "not drawn"; nothing is raised
    assert cocoa.DRAW == {"ok": 1, "failed": 1}                                                # counted for `mc menubar status`


def test_an_icon_that_was_never_drawn_shows_the_letters_mc_until_it_is(cocoa, capsys):
    ctl = cocoa.McController.alloc().init()
    ctl.item = Rec()
    ctl.popover = types.SimpleNamespace(isShown=lambda: False)
    cocoa.DRAW.update(ok=0, failed=0)
    Rec.calls.clear()
    ctl.check_visible()
    assert ctl.fallback is True and ("setTitle_", ("MC",)) in Rec.calls
    assert "never drawn" in capsys.readouterr().out
    Rec.calls.clear()
    ctl.deliver(snap(row(players=[])))                                                          # still never drawn: the letters stay
    assert ("setTitle_", ("MC",)) in Rec.calls and ctl.fallback
    cocoa.DRAW["ok"] = 1                                                                        # it was only slow: the real icon took over
    Rec.calls.clear()
    ctl.deliver(snap(row(players=[])))
    assert ctl.fallback is False and ("setTitle_", ("",)) in Rec.calls and ("setTitle_", ("MC",)) not in Rec.calls
    cocoa.DRAW["ok"] = 3
    ctl.check_visible()                                                                         # drawn fine: nothing changes
    assert ctl.fallback is False and "never drawn" not in capsys.readouterr().out


def test_the_preview_draws_the_icon_and_every_page_light_and_dark(cocoa, tmp_path):
    Rec.calls.clear()
    files = cocoa.preview(str(tmp_path), snap(row(), row("modded", state="stopped", players=[])))
    names = sorted(pathlib.Path(f).name for f in files)
    views = ["overview", "players", "worlds", *(f"settings-{s}" for s in pg.SERVER_SUBS), *(f"more-{s}" for s in pg.MORE_SUBS)]
    pages = [f"{view}-{look}.png" for view in views for look in ("light", "dark")]
    icons = [f"icon-{size}-{level}.png" for size in (18, 36, 128) for level in ("good", "bad")]
    assert names == sorted(pages + icons) and len(files) == 30
    written = [args[0] for name, args in Rec.calls if name == "writeToFile_atomically_"]
    assert sorted(written) == sorted(files) and all(f.startswith(str(tmp_path)) for f in files)   # every picture was really handed to AppKit
    assert len([1 for name, _ in Rec.calls if name == "setAppearance_"]) == 2                       # light, then dark


def test_mc_menubar_preview_tells_you_where_the_pictures_are(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(platform, "IS_MAC", False)
    with pytest.raises(Fail, match="macOS only"):
        menubar.preview()
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: False)
    with pytest.raises(Fail, match="PyObjC"):
        menubar.preview()
    monkeypatch.setattr(menubar, "available", lambda: True)

    class Quick:
        _slow_busy = False

        def snapshot(self, force_slow=False):
            return snap(row())
    monkeypatch.setattr(menubar, "Collector", Quick)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: ran.append(args))
    drawn = []
    fake = types.SimpleNamespace(preview=lambda out, s: drawn.append((out, s.rows[0].name)) or ["a.png", "b.png"])
    monkeypatch.setitem(sys.modules, "mcctl.menubar_mac", fake)
    monkeypatch.setattr(importlib.import_module("mcctl"), "menubar_mac", fake, raising=False)       # `from . import` looks here first
    menubar.preview()
    out = capsys.readouterr().out
    assert drawn == [(str(menubar.ROOT / "logs" / "menubar-preview"), "main")] and "Drew 2 pictures" in out
    assert ran == [["open", str(menubar.ROOT / "logs" / "menubar-preview")]] and "icon-36-good.png" in out
    assert CliRunner().invoke(cli.app, ["menubar", "preview", "--help"]).exit_code == 0


def test_the_icon_logs_where_it_is_and_never_fails_doing_so(cocoa, monkeypatch, capsys):
    ctl = cocoa.McController.alloc().init()
    ctl.item = types.SimpleNamespace(button=lambda: Rec())                                      # a window nobody can read
    ctl.log_position()
    assert capsys.readouterr().out.startswith("menubar: could not read the icon's position")
    frame = types.SimpleNamespace(origin=types.SimpleNamespace(x=1130.0, y=980.0), size=types.SimpleNamespace(width=36.0, height=24.0))
    window = types.SimpleNamespace(frame=lambda: frame, isVisible=lambda: True,
                                   screen=lambda: types.SimpleNamespace(frame=lambda: types.SimpleNamespace(size=types.SimpleNamespace(width=1512.0))))
    ctl.item = types.SimpleNamespace(button=lambda: types.SimpleNamespace(window=lambda: window), isVisible=lambda: True)
    ctl.log_position()
    out = capsys.readouterr().out
    assert "visible=True window_visible=True x=1130 y=980 w=36 h=24 screen_w=1512" in out and f"pid={os.getpid()}" in out
    monkeypatch.setattr(cocoa, "Poller", type("P", (), {"__init__": lambda self, *a: None, "start": lambda self: None}))
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    cocoa.main(None, True)                                                                      # start-up logs who and how
    assert "menubar: started pid=" in capsys.readouterr().out


def test_the_cocoa_module_only_asks_for_colours_and_marks_that_exist(cocoa):
    for level, method in menuicon.LEVEL_COLOR.items():
        assert method.endswith("Color") and cocoa.level_color(level) is not None
    assert cocoa.PAINT.keys() == set(pg.HEIGHT)                                                    # every block kind can be painted
    assert cocoa.level_color("") is not None                                                       # the XP-bar green
    for view in (cocoa.McHeader, cocoa.McPage, cocoa.McFooter):
        assert issubclass(view, cocoa.McClickable)                                                 # one click rule for all three
    header = cocoa.McHeader()
    header.listed = pg.header_regions(snap(row()), "overview")
    assert [r.action for r in header.regions()] == ["worlds", "page", "page", "page", "page"]
    assert [r.action for r in cocoa.McFooter().regions()] == ["dashboard", "quit"]
    page = cocoa.McPage()
    page.placed, _ = pg.layout(pg.build_page("overview", snap(row()), "main"))
    assert {r.action for r in page.regions()} == {"page", "copy", "stop", "restart", "backup"}


# ---------- staying up ----------
class Owner:
    """What the Poller hands its snapshots to (the controller, on the main thread)."""

    def __init__(self):
        self.got = []

    def deliver(self, s):
        self.got.append("snapshot")

    def quit(self):
        self.got.append("quit")

    def reexec(self):
        self.got.append("reexec")


class Steady:
    def snapshot(self):
        return snap(row())


class Gone:
    def snapshot(self):
        return snap(row(state="stopped", players=[]))


def test_the_agents_look_at_the_source_survives_a_file_vanishing_mid_save(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 1")
    (tmp_path / "b.py").symlink_to(tmp_path / "missing.py")                  # an editor's save-by-rename: listed, then gone when looked at
    monkeypatch.setattr(agent, "__file__", str(tmp_path / "agent.py"))
    assert agent.code_stamp() == (tmp_path / "a.py").stat().st_mtime       # the rest still counts; nothing raises


def test_the_poller_keeps_going_whatever_one_pass_throws(cocoa, monkeypatch, capsys):
    owner = Owner()
    poller = cocoa.Poller(owner, Steady(), True)

    def vanished():
        raise FileNotFoundError("mcctl/cli.py")
    monkeypatch.setattr(agent, "code_stamp", vanished)
    assert poller.step() is True and owner.got == ["snapshot"]               # the snapshot got through, and the thread lives on
    monkeypatch.setattr(agent, "code_stamp", lambda: poller.stamp)

    class Broken:
        def snapshot(self):
            raise KeyError("a server nobody expected")
    poller.collector = Broken()
    assert poller.step() is True and owner.got == ["snapshot"]               # no snapshot: nothing delivered, still alive
    poller.collector = Steady()
    owner.deliver = lambda s: 1 / 0
    assert poller.step() is True                                              # a failed hand-over does not end it either
    log = capsys.readouterr().out
    assert log.count("menubar problem: poll failed") == 1 and log.count("menubar problem: reload failed") == 1
    poller.step()
    assert capsys.readouterr().out.count("menubar problem: deliver failed") == 0, "the same trouble is logged once, not every 15 seconds"


def leaving(prefs=None):
    class Nothing:
        def snapshot(self):
            s = snap(row(state="stopped", players=[]))
            s.prefs.update(prefs or {})
            return s
    return Nothing()


def test_the_icon_stays_by_default_and_leaves_only_when_switched_off(cocoa, monkeypatch):
    monkeypatch.setattr(agent, "code_stamp", lambda: 1.0)
    keep = cocoa.Poller(Owner(), leaving(), False)
    assert keep.step(now=keep.started + 10_000) is True                                       # nothing runs: still there to start one
    owner = Owner()
    poller = cocoa.Poller(owner, leaving({"menubar_stay": False}), False)
    assert poller.step(now=poller.started + 5) is True and owner.got == ["snapshot"]          # nothing is up, but it only just appeared
    assert poller.step(now=poller.started + menubar.FIRST_GRACE + 1) is False and owner.got[-1] == "quit"
    stay = cocoa.Poller(Owner(), leaving({"menubar_stay": False}), True)
    assert stay.step(now=stay.started + 10_000) is True                                       # `mc menubar --stay` never leaves
    keep.collector = leaving({"menubar_stay": False})                                         # switched off while it is up:
    assert keep.step(now=keep.started + 10_001) is True                                       # ... the usual 20 seconds start now
    assert keep.step(now=keep.started + 10_000 + menubar.LINGER + 1) is False


def test_the_icon_restarts_into_new_code_only_when_it_has_settled_and_imports(cocoa, monkeypatch, capsys):
    owner = Owner()
    poller = cocoa.Poller(owner, Steady(), True)
    before = poller.stamp
    stamp = [before + 5]
    monkeypatch.setattr(agent, "code_stamp", lambda: stamp[0])
    checks = []
    monkeypatch.setattr(menubar, "import_problem", lambda: checks.append(True) or "SyntaxError: invalid syntax (cli.py, line 3)")
    assert poller.step(now=100.0) and checks == []                                            # just changed: wait and see
    stamp[0] = before + 6                                                                     # ... and it changed again (a burst of saves)
    assert poller.step(now=111.0) and checks == []                                            # the quiet period starts over
    assert poller.step(now=125.0) and len(checks) == 1                                        # quiet for 14 s: now it checks the code
    assert "does not import yet" in capsys.readouterr().out and poller.stamp == before and "reexec" not in owner.got
    assert poller.step(now=140.0) and len(checks) == 1 and capsys.readouterr().out.count("does not import yet") == 0   # not every pass
    monkeypatch.setattr(menubar, "import_problem", lambda: None)
    assert poller.step(now=160.0) and owner.got.count("reexec") == 1 and poller.stamp == before + 6   # fixed: now it restarts
    assert poller.step(now=190.0) and owner.got.count("reexec") == 1                            # and asks once
    stamp[0] = before + 6
    assert poller.step(now=500.0) and owner.got.count("reexec") == 1                            # a change that was undone needs nothing


def test_checking_that_new_code_imports(monkeypatch):
    run = []

    def fake(result):
        def call(args, **kw):
            run.append((args, kw))
            if isinstance(result, BaseException):
                raise result
            return result
        return call
    done = subprocess.CompletedProcess
    monkeypatch.setattr(subprocess, "run", fake(done([], 0, "", "")))
    assert menubar.import_problem() is None
    args, kw = run[0]
    assert args[-1] == "import mcctl.cli, mcctl.menubar_mac" and kw["cwd"] == core.ROOT and kw["env"]["PYTHONPATH"] == str(core.ROOT)
    monkeypatch.setattr(subprocess, "run", fake(done([], 1, "", "Traceback (most recent call last):\n  File \"x\"\nSyntaxError: invalid syntax\n")))
    assert menubar.import_problem() == "SyntaxError: invalid syntax"                           # the last line says what is wrong
    monkeypatch.setattr(subprocess, "run", fake(subprocess.TimeoutExpired("python", 30)))
    assert "took too long" in menubar.import_problem()                                          # unsure is not a reason to restart
    monkeypatch.setattr(subprocess, "run", fake(OSError("no python")))
    assert "no python" in menubar.import_problem()


def test_one_server_that_cannot_be_read_still_counts_as_running(make_server, collector, monkeypatch, capsys):
    make_server("pytest-a")
    make_server("pytest-b", port=25566)
    c = collector(**{"pytest-a": running("pytest-a"), "pytest-b": running("pytest-b")})
    real = c.row

    def bad(s, names):
        if s.name == "pytest-a":
            raise TypeError("a corrupt ops.json")
        return real(s, names)
    monkeypatch.setattr(c, "row", bad)
    monkeypatch.setattr(servers.Server, "state", lambda self, sessions=None: "running")
    got = c.snapshot()
    assert [r.name for r in got.rows] == ["pytest-a", "pytest-b"]                               # not dropped: dropping a running server ends the icon
    assert got.row("pytest-a").state == "running" and got.row("pytest-b").players == ["Steve"]
    assert menubar.alive(got)
    c.snapshot()
    assert capsys.readouterr().out.count("menubar problem: reading pytest-a") == 1             # said once


def test_a_handler_that_fails_is_logged_once_and_never_reaches_appkit(cocoa, capsys, monkeypatch):
    monkeypatch.setattr(menubar, "LEAVING", False)                                               # (menuQuit_ below says goodbye)
    page = cocoa.McPage()
    page.placed = (pg.Placed(pg.Block("a kind nobody paints"), 0, 10),)
    page.drawRect_(None)                                                                         # would be a KeyError inside AppKit's drawing
    page.drawRect_(None)
    log = capsys.readouterr().out
    assert log.count("menubar problem: draw failed") == 1 and "KeyError" in log
    ctl = cocoa.McController.alloc().init()
    ctl.popover = types.SimpleNamespace(isShown=lambda: 1 / 0)
    ctl.toggle_(None)                                                                            # a click handler
    ctl.appResigned_(None)
    ctl.popoverDidClose_(None)
    ctl.menuCount_(None)
    ctl.menuDashboard_(None)
    ctl.menuQuit_(None)


def test_the_drawing_handler_reports_a_failure_to_appkit_without_raising(cocoa, monkeypatch, capsys):
    monkeypatch.setattr(cocoa, "NSImage", types.SimpleNamespace(imageWithSize_flipped_drawingHandler_=lambda size, flipped, handler: handler))
    cocoa._images.clear()
    cocoa.DRAW.update(ok=0, failed=0)

    def boom(*a):
        raise ValueError("no")
    monkeypatch.setattr(cocoa, "paint_cube", boom)
    assert cocoa.cube_image("bad", True, 18.0)(None) is False                                    # "not drawn", not an exception
    assert cocoa.DRAW == {"ok": 0, "failed": 1} and "ValueError" in capsys.readouterr().out


def test_leaving_on_purpose_is_remembered_so_nothing_brings_the_icon_back(cocoa, monkeypatch):
    monkeypatch.setattr(menubar, "LEAVING", False)
    ctl = cocoa.McController.alloc().init()
    ctl.snap = snap(row())
    menubar.mark("running", pid=4242)
    ended = []
    monkeypatch.setattr(cocoa, "NSApplication", types.SimpleNamespace(
        sharedApplication=lambda: types.SimpleNamespace(terminate_=lambda x: ended.append(True))))
    ctl.quit()                                                                                   # Quit in the menu, or the 20 s idle exit
    assert ended == [True] and menubar.read_state()["state"] == "exited"
    menubar.beat()
    assert menubar.read_state()["state"] == "exited", "a late heartbeat must not undo a goodbye"


def _dead_icon(now, beat_age=300, revived=()):
    """A state file left by an icon that is gone: 'running', no process holding the lock."""
    core.write_json_atomic(menubar.STATE, {"state": "running", "pid": 99999999, "beat": now - beat_age, "revived": list(revived)})


def _server_up(monkeypatch, up=True):
    monkeypatch.setattr(core, "session_names", lambda: set())
    monkeypatch.setattr(servers.Server, "up", lambda self, sessions=None: up)


def test_the_agent_brings_back_an_icon_that_died_while_a_server_runs(make_server, monkeypatch):
    make_server("pytest-a")
    _server_up(monkeypatch)
    started = []
    monkeypatch.setattr(menubar, "ensure_running", lambda stay=False, force=False: started.append(True) or True)
    now = time.time()
    _dead_icon(now)
    said = menubar.supervise(now)
    assert started == [True] and "started it again" in said
    assert menubar.read_state()["revived"] == [now] and menubar.read_state()["beat"] == now    # one try per death, not one per tick
    assert menubar.supervise(now + 30) is None and started == [True]                            # ... while it starts up


def test_the_agent_leaves_an_icon_alone_that_left_on_purpose_or_has_nothing_to_show(make_server, monkeypatch):
    make_server("pytest-a")
    started = []
    monkeypatch.setattr(menubar, "ensure_running", lambda stay=False, force=False: started.append(True) or True)
    now = time.time()
    _server_up(monkeypatch)
    menubar.mark("exited")                                                                       # Quit, `mc menubar stop`, or it left by itself
    assert menubar.supervise(now) is None
    _dead_icon(now, beat_age=5)                                                                  # just now: a restart into new code is under way
    assert menubar.supervise(now) is None
    _dead_icon(now)
    core.save_setting("menubar_stay", False)
    _server_up(monkeypatch, up=False)                                                            # it died, but nothing is running: nothing to show
    assert menubar.supervise(now) is None and menubar.read_state()["state"] == "exited"
    lock = menubar.acquire()
    try:
        _server_up(monkeypatch)
        _dead_icon(now)
        assert menubar.supervise(now) is None                                                    # it is alive after all
    finally:
        lock.close()
    assert started == []


def test_an_icon_that_keeps_dying_is_tried_three_times_then_left_alone(make_server, monkeypatch):
    make_server("pytest-a")
    _server_up(monkeypatch)
    started = []
    monkeypatch.setattr(menubar, "ensure_running", lambda stay=False, force=False: started.append(True) or True)
    now = time.time()
    said = []
    for i in range(4):
        _dead_icon(now + i * 100, revived=[now + k * 100 for k in range(i)])
        said.append(menubar.supervise(now + i * 100))
    said.append(menubar.supervise(now + 400))                                                    # the state file now remembers it gave up
    assert len(started) == menubar.REVIVE_MAX and said[:3].count(None) == 0
    assert "keeps dying" in said[3] and said[4] is None                                          # the give-up is said once
    _dead_icon(now + 5000, revived=[now, now + 100, now + 200])
    assert menubar.supervise(now + 5000) and len(started) == menubar.REVIVE_MAX + 1             # a quiet quarter hour later it may try again


def test_the_agent_asks_the_supervisor_on_every_pass_and_survives_it_failing(make_server, monkeypatch):
    make_server("pytest-a")
    for name, value in (("reconcile", lambda *a: None), ("record_metrics", lambda *a: None)):
        monkeypatch.setattr(agent, name, value)
    monkeypatch.setattr(agent.vpn, "heal", lambda: None)
    monkeypatch.setattr(agent.share, "bonjour_ensure", lambda: None)
    monkeypatch.setattr(agent.voice, "maintain", lambda s, log: None)
    seen = []
    monkeypatch.setattr(menubar, "supervise", lambda: seen.append(True) or "the menu bar icon had died")
    agent.tick({})
    assert seen == [True]
    monkeypatch.setattr(menubar, "supervise", lambda: 1 / 0)
    agent.tick({})                                                                               # never takes the agent down


def test_menubar_log_is_rotated_when_a_new_icon_starts(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.delenv("MC_NO_MENUBAR")
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(menubar, "available", lambda: True)
    menubar.LOG.parent.mkdir(exist_ok=True)
    menubar.LOG.write_bytes(b"x" * (menubar.LOG_MAX + 1))
    assert menubar.ensure_running()
    old = menubar.LOG.with_name(menubar.LOG.name + ".1")
    assert old.stat().st_size == menubar.LOG_MAX + 1 and menubar.LOG.stat().st_size == 0
    menubar.LOG.write_bytes(b"small")
    assert menubar.ensure_running() and menubar.LOG.read_bytes() == b"small"                    # a small log is left alone


def test_stopping_the_icon_says_so_in_the_state_file(monkeypatch):
    menubar.mark("running", pid=os.getpid())
    monkeypatch.setattr(menubar, "running_pid", lambda: None)
    assert menubar.stop() is False and menubar.read_state()["state"] == "exited"                # even with nothing to stop: it was the user's call


def test_the_popover_is_one_size_and_nothing_moves_when_a_world_appears(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row())
    Rec.calls.clear()
    ctl.deliver(snap(row(), row("modded", state="stopped", players=[])))                           # a second world appears while it is open
    ctl.show_popover()
    assert not any(n in ("setContentSize_", "setFrame_", "setFrameSize_") for n, _ in Rec.calls)
    assert "frame" not in vars(cocoa.McHeader), "never shadow NSView.frame"


def test_status_says_when_the_icon_died_and_whether_the_agent_brought_it_back(capsys):
    assert menubar.status() is False and "did not leave on purpose" not in capsys.readouterr().out        # never started, or left on purpose
    now = time.time()
    _dead_icon(now)
    assert menubar.status() is False
    out = capsys.readouterr().out
    assert "did not leave on purpose" in out and "starts it again within a minute, if it stays" in out
    menubar.mark("exited")
    menubar.status()
    assert "did not leave on purpose" not in capsys.readouterr().out                                        # a goodbye is not a crash
    core.write_json_atomic(menubar.STATE, {"state": "running", "pid": os.getpid(), "beat": now - 8, "revived": [now - 120]})
    lock = menubar.acquire()
    try:
        assert menubar.status() is True
        out = capsys.readouterr().out
        assert "heartbeat just now; the agent brought it back 1 time in the last 15 minutes" in out
    finally:
        lock.close()


def test_the_popover_still_opens_when_a_page_cannot_be_built(cocoa, monkeypatch, capsys):
    monkeypatch.setattr(cocoa, "Poller", type("P", (), {"__init__": lambda self, *a: None, "start": lambda self: None,
                                                        "wake": lambda self: None, "open": False}))
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    ctl = cocoa.McController.alloc().init()
    ctl.setup(None, False)
    ctl.snap = snap(row())
    ctl.show_popover()
    shown = list(ctl.pageview.placed)
    monkeypatch.setattr(pg, "build_page", lambda *a, **k: 1 / 0)
    Rec.calls.clear()
    ctl.show_popover()                                                                              # a page bug must not make the icon do nothing
    assert any(n == "showRelativeToRect_ofView_preferredEdge_" for n, _ in Rec.calls)
    assert ctl.pageview.placed == shown and ctl.footer.server == "main"                             # the last page stays, the footer (Quit) works
    assert capsys.readouterr().out.count("menubar problem: page failed") == 1


def test_the_poller_thread_really_runs_and_stops_when_told_to(cocoa, monkeypatch):
    owner = Owner()
    poller = cocoa.Poller(owner, Steady(), True)
    monkeypatch.setattr(agent, "code_stamp", lambda: poller.stamp)
    monkeypatch.setattr(menubar, "POLL_CLOSED", 0.05)
    poller.start()
    deadline = time.time() + 5
    while len(owner.got) < 3 and time.time() < deadline:
        time.sleep(0.02)
    assert len(owner.got) >= 3 and poller.is_alive()                  # it keeps polling, pass after pass
    poller.halt()
    poller.join(5)
    assert not poller.is_alive()


# ---------- what a click does next: at once, then a tick or the reason ----------
def test_a_click_says_what_it_is_doing_at_once_then_shows_a_tick(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row(state="stopped", players=[]))
    cocoa.later.clear()
    click(ctl, "start", "main")
    assert page_words(ctl) == ["Starting..."] and ctl.header.word == "Starting..." and ctl.header.lv == "busy"
    assert ctl.ran == [("start", "main", "now")] and ctl.poller.hurry                              # ... and it looks every second
    assert not any(r.action for r in ctl.pageview.regions() if r.action == "start")                # no second start by a double click
    ctl.deliver(snap(row(state="starting", players=[])))
    assert page_words(ctl) == ["Starting...", "Stop"]                                              # launched: it can still be stopped
    ctl.answers[-1]("'main' is up.")                                                               # the call returns
    ctl.deliver(snap(row()))
    assert messages(ctl) == [("Started", "good")] and page_words(ctl) == ["Stop", "Restart", "Back up"] and not ctl.poller.hurry
    later = cocoa.time.monotonic() + pg.TICK_SECONDS + 1
    monkeypatch.setattr(cocoa.time, "monotonic", lambda: later)
    ctl.deliver(snap(row()))
    assert messages(ctl) == [] and ctl.pending == {}                                               # the tick has had its say


def test_a_failure_shows_the_reason_in_the_menu_until_it_is_clicked_away(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row(state="stopped", players=[]), row("modded", state="stopped", players=[]))
    click(ctl, "start", "main")
    ctl.answers[-1](menubar.Failed("Port 25565 is already used by another program."))
    assert messages(ctl) == [("Couldn't start: Port 25565 is already used by another program.", "bad")]
    assert page_words(ctl) == ["Start", "Back up"]
    ctl.show_popover()                                                                             # still there on the next look
    assert messages(ctl)
    click(ctl, "worlds")
    assert next(p.block for p in ctl.pageview.placed if p.block.label == "main").value.startswith("Couldn't start")
    click(ctl, "world", "main")
    click(ctl, "dismiss")
    assert messages(ctl) == [] and ctl.pending == {}


def test_a_world_can_be_started_from_the_list_and_a_late_answer_is_ignored(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row(state="stopped", players=[]), row("modded", state="stopped", players=[]))
    click(ctl, "worlds")
    click(ctl, "start", "modded")
    words = {p.block.label: (p.block.value, p.block.buttons[0].label) for p in ctl.pageview.placed if p.block.kind == "world"}
    assert words == {"main": ("Stopped", "Start"), "modded": ("Starting...", "Starting...")} and ctl.list_open
    ctl.ask = lambda warning: "now"
    ctl.deliver(snap(row(state="stopped", players=[]), row("modded", state="starting", players=[])))
    click(ctl, "stop", "modded")                                                                   # changed my mind
    assert ctl.pending["modded"].action == "stop"
    ctl.answers[0](menubar.Failed("it was stopped"))                                               # the start's answer arrives late
    assert ctl.pending["modded"].action == "stop" and ctl.pending["modded"].phase == "working"
    ctl.answers[1]("stopped")
    ctl.deliver(snap(row(state="stopped", players=[]), row("modded", state="stopped", players=[])))
    assert ctl.pending["modded"].phase == "done" and ctl.pending["modded"].message == "Stopped"


def test_copying_the_invite_never_takes_the_place_of_a_button_at_work(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row(state="stopped", players=[]))
    click(ctl, "start", "main")
    click(ctl, "page", "players")
    click(ctl, "invite", "main")
    assert ctl.pending["main"].action == "start" and ctl.ran[-1] == ("invite", "main", "now")


def test_what_a_pending_button_becomes():
    start = pg.Pending("main", "start", since=100.0)
    stopped, starting, up = row(state="stopped", players=[]), row(state="starting", players=[]), row()
    assert pg.settle(start, up, 101.0) == start                                                    # not back yet: keep saying Starting
    back = pg.finish(start, "ok", False, "now", 110.0)
    assert back.returned and back.phase == "working"
    assert pg.settle(back, starting, 111.0).phase == "working" and pg.settle(back, stopped, 111.0).phase == "working"
    done = pg.settle(back, up, 112.0)
    assert (done.phase, done.message) == ("done", "Started") and pg.settle(done, up, 112.0 + pg.TICK_SECONDS) is None
    assert pg.settle(back, row(state="crashed", players=[]), 111.0).phase == "failed"
    gone = pg.settle(back, stopped, 110.0 + pg.START_GRACE + 1)
    assert gone.phase == "failed" and "Open Dashboard" in gone.message
    assert pg.settle(gone, stopped, 9999.0) == gone and pg.settle(gone, up, 9999.0) is None        # a failure stays, unless it came up
    assert pg.settle(start, None, 101.0) is None                                                   # the world is gone
    for action, word in (("stop", "Stopped"), ("backup", "Backup made"), ("cancel", "Cancelled")):
        assert pg.finish(pg.Pending("main", action), "x", False, "now", 1.0).message == word
    warned = pg.finish(pg.Pending("main", "stop"), "main will stop in 1 minute.", False, "warn", 1.0)
    assert (warned.phase, warned.message) == ("done", "main will stop in 1 minute.")
    assert pg.finish(pg.Pending("main", "set"), "main: pvp = false", False, "now", 1.0) is None
    assert pg.finish(pg.Pending("main", "set"), "saved. Restart to apply.", False, "now", 1.0).phase == "done"


def test_the_open_popover_looks_every_second_only_while_something_starts_or_stops(cocoa):
    assert not pg.in_motion(snap(row())) and not pg.in_motion(snap(row(busy="backing up")))
    for moving in (row(state="starting"), row(busy="stopping"), row(countdown="stop", countdown_left=5)):
        assert pg.in_motion(snap(moving))
    assert pg.in_motion(snap(row()), {"main": pg.Pending("main", "stop")})
    assert not pg.in_motion(snap(row()), {"main": pg.Pending("main", "backup")})
    assert not pg.in_motion(snap(row()), {"main": pg.Pending("main", "stop", phase="done")})
    poller = cocoa.Poller(Owner(), Steady(), True)
    assert poller.interval() == menubar.POLL_CLOSED
    poller.hurry = True
    assert poller.interval() == menubar.POLL_CLOSED                                              # closed costs what it did
    poller.open = True
    assert poller.interval() == menubar.POLL_BUSY == 1
    poller.hurry = False
    assert poller.interval() == menubar.POLL_OPEN


def test_opening_the_popover_asks_for_everything_again():
    c = menubar.Collector(FakeSampler())
    c._slow_at = 50.0
    c.refresh_soon()
    assert c._slow_at is None


# ---------- the keyboard, hover, tips and VoiceOver ----------
def test_arrows_walk_the_regions_row_by_row():
    s = snap(row())
    head = list(pg.header_regions(s, "overview"))
    placed, _ = pg.layout(pg.build_page("overview", s, "main"))
    page = [pg.Region(r.x + pg.PAGE_X, r.y + pg.PAGE_Y, r.w, r.h, r.action, r.arg) for p in placed for r in p.regions]
    everything = head + page
    at = pg.move_focus(everything, None, "down")
    assert at.action == "worlds" and pg.move_focus(everything, None, "up").action in ("stop", "restart", "backup")
    at = pg.move_focus(everything, at, "down")
    assert at.action == "page"
    left = at
    while pg.move_focus(everything, left, "left") != left:
        left = pg.move_focus(everything, left, "left")
    assert left.arg == "overview"
    assert [pg.move_focus(everything, left, "right").arg, pg.move_focus(everything, left, "left").arg] == ["players", "overview"]
    seen, at = [], left
    for _ in range(len(everything)):
        seen.append(at.action)
        at = pg.move_focus(everything, at, "next")
    assert at == left and set(seen) == {"worlds", "page", "copy", "stop", "restart", "backup"}     # Tab reaches everything, round
    assert pg.move_focus(everything, head[0], "prev").action == "backup"
    bottom = pg.move_focus(everything, None, "up")
    assert pg.move_focus(everything, bottom, "down") == bottom                                     # nothing further down
    assert pg.move_focus([pg.Region(0, 0, 30, 30, "")], None, "down") is None                      # disabled: stepped over


def test_return_presses_and_esc_closes_the_list_first(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row(), row("modded", state="stopped", players=[]))
    closed = []
    ctl.close_popover = lambda: closed.append(True)
    down, right, enter, space, esc = 125, 124, 36, 49, 53
    assert ctl.key(down) and ctl.focused()[1].action == "worlds"
    ctl.key(enter)
    assert ctl.list_open
    ctl.key(down), ctl.key(down)
    assert (ctl.focused()[1].action, ctl.focused()[1].arg) == ("world", "modded")                  # past the picker, down the list
    ctl.key(right)
    assert (ctl.focused()[1].action, ctl.focused()[1].arg) == ("start", "modded")                  # and across to its button
    ctl.key(esc)
    assert not ctl.list_open and not closed                                                        # the list goes first
    ctl.key(esc)
    assert closed == [True]                                                                        # then the popover
    ctl.focus = None
    ctl.key(down), ctl.key(down), ctl.key(right)
    tab = ctl.focused()[1]
    assert tab.action == "page"
    ctl.key(space)
    assert ctl.page == tab.arg
    assert ctl.key(12) is False                                                                    # any other key is not taken
    assert ctl.focused_in("header") is not None and ctl.focused_in("footer") is None
    ctl.drop_focus()                                                                               # the mouse takes over
    assert ctl.focused() is None


def test_hover_lights_a_region_and_shows_its_tip(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row())
    stop = next(r for r in ctl.pageview.regions() if r.action == "stop")
    Rec.calls.clear()
    ctl.pageview.point_at(stop)
    assert ctl.pageview.state_of(stop) == "hover" and ("setNeedsDisplay_", (True,)) in Rec.calls
    ctl.pageview.pressed = stop
    assert ctl.pageview.state_of(stop) == "down"
    ctl.pageview.pressed = None
    point = types.SimpleNamespace(x=stop.x + 3, y=stop.y + 3)
    assert ctl.pageview.view_stringForToolTip_point_userData_(None, 1, point, None) == "Stop this world"
    ctl.pageview.mouseExited_(None)
    assert ctl.pageview.hover is None


def test_voiceover_gets_an_element_for_every_region_and_can_press_it(cocoa, monkeypatch):
    ctl = controller(cocoa, monkeypatch, row())
    for view in (ctl.header, ctl.footer):
        assert [e.mc_region for e in view.elements if e.mc_region] == list(view.regions())
    pressable = [e.mc_region for e in ctl.pageview.elements if e.mc_region]
    assert sorted((r.action, r.arg) for r in pressable) == sorted((r.action, r.arg) for r in ctl.pageview.regions())
    assert len(ctl.pageview.elements) > len(pressable)                                             # the lines of text are read too
    players = next(e for e in ctl.header.elements if e.mc_region and e.mc_region.arg == "players")
    assert players.accessibilityPerformPress() is True and ctl.page == "players"
    same = ctl.header.elements
    ctl.deliver(snap(row()))
    assert ctl.header.elements is same                                                             # unchanged: VoiceOver keeps its place


# ---------- mc serv ----------
def test_a_world_mc_serv_runs_says_so_and_is_stopped_there():
    served = row(mcserve=True)
    (button,) = pg.actions(served, portal="http://localhost:8080")
    assert (button.label, button.action, button.arg, button.enabled) == ("Stop in mc serv", "portal", "http://localhost:8080", True)
    assert not pg.actions(served)[0].enabled                                                       # its page is not answering
    over = pg.build_page("overview", snap(served), "main")
    assert labels(over)["Run by"].value == "mc serv" and any("not answering at localhost:8080" in b.label for b in over)
    for sub in pg.SERVER_SUBS:                                                                     # its settings can only be looked at
        blocks = pg.build_page("settings", snap(served, portal="http://localhost:8080"), "main", sub=sub)
        assert not {"toggle", "stepper"} & set(kinds(blocks)) and blocks[-1].buttons[0].action == "portal", sub


def test_the_collector_marks_the_worlds_mc_serv_runs(make_server, collector):
    make_server("pytest-a")
    got = collector(**{"pytest-a": running("pytest-a", managed_by="mcserve")}).snapshot()
    assert got.row("pytest-a").mcserve and got.row("pytest-a").label == "26.3 Fabric"
    assert got.portal == "" and got.portal_address == "http://localhost:8080"


def test_only_an_address_on_this_mac_can_be_set_for_mc_serv():
    assert menubar.clean_portal("localhost:8081") == "http://localhost:8081"
    assert menubar.clean_portal(" https://127.0.0.1:9081/ ") == "https://127.0.0.1:9081"
    assert menubar.clean_portal("http://[::1]:8080") == "http://[::1]:8080"
    for bad in ("", None, "http://192.168.1.4:8080", "example.com", "file:///etc/hosts", "http://localhost:8080/x",
                "http://me:pw@localhost:8080", "localhost:99999", "localhost:0", "http://localhost.example.com", "a b", "-g"):
        assert menubar.clean_portal(bad) is None, bad
    assert menubar.portal_address() == "http://localhost:8080"
    assert menubar.set_portal_address("localhost:8081") == "http://localhost:8081" == menubar.portal_address()
    with pytest.raises(Fail):
        menubar.set_portal_address("example.com")
    core.save_setting("mcserve_url", "http://example.com")                                          # edited by hand: not used
    assert menubar.portal_address() == "http://localhost:8080"
    assert "address: http://localhost:9000" in menubar.perform("address", "localhost:9000")


def test_mc_serv_is_offered_only_when_its_page_answers():
    class Handler(BaseHTTPRequestHandler):
        reply = b'{"status": "ok"}'

        def do_GET(self):
            self.send_response(200 if self.path == "/api/healthz" else 404)
            self.end_headers()
            self.wfile.write(self.reply)

        def log_message(self, *a):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://localhost:{server.server_address[1]}"
    try:
        assert REAL_PORTAL_ANSWERS(url) is True
        Handler.reply = b"<html>some other program</html>"
        assert REAL_PORTAL_ANSWERS(url) is False
    finally:
        server.shutdown()
        server.server_close()
    assert REAL_PORTAL_ANSWERS(url) is False                                                       # nothing there


def test_the_portal_button_opens_only_a_checked_address(monkeypatch):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: ran.append(args))
    assert menubar.perform("portal", "http://localhost:8080") == "" and ran == [["open", "http://localhost:8080"]]
    assert isinstance(menubar.perform("portal", "file:///etc/hosts"), menubar.Failed) and len(ran) == 1


# ---------- held on old code, and behind the notch ----------
def test_on_hold_the_icon_neither_restarts_into_new_code_nor_leaves(cocoa, monkeypatch):
    owner = Owner()
    poller = cocoa.Poller(owner, leaving({"menubar_stay": False}), False)
    changed = poller.stamp + 5
    monkeypatch.setattr(agent, "code_stamp", lambda: changed)
    monkeypatch.setattr(menubar, "import_problem", lambda: None)
    core.save_setting("agent_hold", time.time())
    for at in (100.0, 200.0, 10_000.0):
        assert poller.step(now=poller.started + at) is True
    assert set(owner.got) == {"snapshot"}                                                          # no reexec, no quit
    core.save_setting("agent_hold", None)                                                          # `mc agent hold off`
    poller.collector = Steady()
    poller.step(now=20_000.0)
    assert "reexec" not in owner.got                                                               # the quiet period starts over
    poller.step(now=20_011.0)
    assert owner.got.count("reexec") == 1


def test_an_icon_knows_it_restarted_itself(monkeypatch):
    monkeypatch.delenv(menubar.FRESH_ENV, raising=False)
    assert menubar.restarted_itself() is False                                                     # never started
    menubar.mark("running", pid=os.getpid())
    assert menubar.restarted_itself() is True                                                      # the same process: it exec'd itself
    menubar.mark("running", pid=4242)
    assert menubar.restarted_itself() is False
    menubar.mark("running", pid=os.getpid())
    monkeypatch.setenv(menubar.FRESH_ENV, "1")
    assert menubar.restarted_itself() is False and menubar.FRESH_ENV not in os.environ             # started afresh: not again


def test_behind_the_notch_after_a_restart_it_starts_fresh_once(cocoa, monkeypatch, capsys):
    started = []
    monkeypatch.setattr(menubar, "start_fresh", lambda lock, stay: started.append(stay) or None)
    ended = []
    monkeypatch.setattr(cocoa, "NSApplication", types.SimpleNamespace(
        sharedApplication=lambda: types.SimpleNamespace(terminate_=lambda x: ended.append(True))))
    ctl = cocoa.McController.alloc().init()
    ctl.item, ctl.poller, ctl.lock, ctl.stay = Rec(), Idle(), None, False
    cocoa.DRAW.update(ok=1, failed=0)
    ctl.behind_notch = lambda: True
    cocoa.later.clear()
    ctl.check_visible()
    assert cocoa.later == []                                                                       # an ordinary start: nothing to do
    ctl.restarted = True
    ctl.check_visible()
    assert [delay for delay, _ in cocoa.later] == [4.0]                                            # looks once more first
    ctl.behind_notch = lambda: False
    cocoa.later[0][1]()
    assert started == [] and ended == []                                                           # it had only not been laid out yet
    ctl.behind_notch = lambda: True
    cocoa.later[0][1]()
    assert started == [False] and ended == [True] and "starting fresh once" in capsys.readouterr().out


def test_behind_the_notch_is_read_from_the_screen(cocoa):
    def item(x, notch_width):
        area = types.SimpleNamespace(origin=types.SimpleNamespace(x=956.0), size=types.SimpleNamespace(width=notch_width))
        window = types.SimpleNamespace(frame=lambda: types.SimpleNamespace(origin=types.SimpleNamespace(x=x)),
                                       screen=lambda: types.SimpleNamespace(auxiliaryTopRightArea=lambda: area))
        return types.SimpleNamespace(button=lambda: types.SimpleNamespace(window=lambda: window))
    ctl = cocoa.McController.alloc().init()
    for x, width, behind in ((0.0, 772.0, True), (1034.0, 772.0, False), (0.0, 0.0, False)):
        ctl.item = item(x, width)
        assert ctl.behind_notch() is behind, (x, width)
    ctl.item = types.SimpleNamespace(button=lambda: None)
    assert ctl.behind_notch() is False


def test_starting_fresh_hands_the_lock_to_a_new_process(monkeypatch):
    monkeypatch.setattr(menubar, "LEAVING", False)
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: spawned.append((args, kw)))
    menubar.LOG.parent.mkdir(exist_ok=True)
    lock = menubar.acquire()
    assert menubar.start_fresh(lock, True) is None and lock.closed and menubar.LEAVING
    args, kw = spawned[0]
    assert args[1:] == ["-m", "mcctl", "menubar", "run", "--stay"] and kw["start_new_session"]
    assert kw["env"][menubar.FRESH_ENV] == "1"
    menubar.LEAVING = False

    def refuse(args, **kw):
        raise OSError("no more processes")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    lock = menubar.acquire()
    again = menubar.start_fresh(lock, False)
    assert again is not None and not again.closed and not menubar.LEAVING                          # it carries on
    again.close()


def test_the_crash_badge_is_a_shape_of_its_own_and_stays_inside_the_icon():
    assert len(menuicon.CRASH_BADGE) == 3
    edge = menuicon.BADGE_RING / 2
    for x, y in menuicon.CRASH_BADGE:
        assert edge <= x <= menuicon.SIZE - edge and edge <= y <= menuicon.SIZE - edge
    assert menuicon.BADGE[2] >= 3.6                                                                # a bigger dot
    ns = "{http://www.w3.org/2000/svg}"
    bad, good = ET.fromstring(menuicon.svg("bad")), ET.fromstring(menuicon.svg("good"))
    assert bad.find(f"{ns}circle") is None and len(bad.findall(f"{ns}rect")) == 2 and good.find(f"{ns}circle") is not None
