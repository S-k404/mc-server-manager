"""The menu bar icon: the grass block, the six pages, the buttons, and when the icon lives. Offline, and no AppKit needed: the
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

import psutil
import pytest
from typer.testing import CliRunner

from mcctl import agent, backups, cat, cli, metrics, core, countdown, events, menubar, menuicon, network, platform, servers, share, vpn
from mcctl import container as dk
from mcctl import menupages as pg
from mcctl.core import Fail
from mcctl.resources import ServerStats, SystemStats

LAN = "10.77.88.99"                       # a distinctive fake Wi-Fi address: if it shows up on any page, something leaked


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
    rows = [row(players=[f"Player{n}" for n in range(12)], addresses=[("This Mac", "localhost:25565"), ("Wi-Fi", f"{LAN}:25565"),
                                                                       ("Internet", "203.0.113.2:49333")]),
            row("modded", players=[]), row("third")]
    return snap(*rows, net=dict(FULL_NET), wanted_vpn=True)


def test_every_page_fits_its_space_and_stays_ascii(monkeypatch):
    s = busy_everything(monkeypatch)
    for page in pg.PAGES:
        blocks = pg.build_page(page, s, "main")
        placed, total = pg.layout(blocks)
        assert total <= pg.PAGE_H, f"{page} is {total} points tall, the page has {pg.PAGE_H}"
        for t in text_of(blocks):
            assert all(32 <= ord(c) < 127 or c == "\t" for c in t), (page, t)
    stopped = snap(row(state="stopped", players=[]), net={"vpn_on": False, "mac_vpn": False})
    for page in pg.PAGES:                                                          # and nothing needs a running server to draw
        for luck in (None, 0.0):
            assert pg.layout(pg.build_page(page, stopped, "main", luck))[1] <= pg.PAGE_H
            assert pg.layout(pg.build_page(page, snap(), None, luck))[1] <= pg.PAGE_H


def test_overview_reads_like_the_server_and_ends_with_its_buttons():
    blocks = pg.build_page("overview", snap(row()), "main")
    kinds = [(b.kind, b.label) for b in blocks]
    assert kinds[:3] == [("hero", "Online"), ("kv", "Players"), ("kv", "Join")]
    assert [k for k, _ in kinds[3:]] == ["bar", "bar", "bar", "buttons"]
    values = {b.label: b.value for b in blocks if b.kind in ("kv", "bar")}
    assert values["Players"] == "2 / 20" and values["Tick"] == "3.2 ms | 20.0 TPS"
    assert values["Memory"] == "3.1 / 8 GB" and values["Join"] == f"{LAN}:25565"
    stopped = pg.build_page("overview", snap(row(state="stopped", players=[])), "main")
    assert [(b.kind, b.label) for b in stopped if b.kind in ("hero", "kv")] == [("hero", "Stopped"), ("kv", "Last backup")]
    assert pg.build_page("overview", snap(), None)[0].label == "No servers yet"


def test_players_page_lists_names_marks_ops_and_caps_the_list():
    blocks = pg.build_page("players", snap(row(players=["steve", "Alex", "Zed"])), "main")
    players = [(b.label, b.tag) for b in blocks if b.kind == "player"]
    assert players == [("Alex", "OP"), ("steve", ""), ("Zed", "")]               # sorted without regard to case
    assert blocks[0].label == "Online (3 of 20)"
    many = pg.build_page("players", snap(row(players=[f"p{n}" for n in range(9)])), "main")
    assert sum(b.kind == "player" for b in many) == pg.MAX_PLAYERS_SHOWN and any(b.label == "+6 more" for b in many)
    assert pg.build_page("players", snap(row(players=[])), "main")[0].label == "No one online"
    assert "stopped" in pg.build_page("players", snap(row(state="stopped")), "main")[0].label


def test_network_page_covers_docker_vpn_forwarding_and_the_address():
    internet = [("This Mac", "localhost:25565"), ("Internet", "203.0.113.2:49333")]
    blocks = pg.build_page("network", snap(row(addresses=internet), net=dict(FULL_NET)), "main")
    shown = {b.label: (b.value, b.level, b.copy) for b in blocks if b.kind == "kv"}
    assert shown["Sharing"][0] == "Hidden" and shown["Wi-Fi"] == ("hidden", "off", "")
    assert shown["Docker"] == ("running", "good", "") and shown["VPN tunnel"] == ("healthy", "good", "")
    assert shown["Forwarder"][0] == "running" and shown["Forwarded port"] == ("49333", "good", "")
    assert shown["Address"] == ("203.0.113.2:49333", "good", "203.0.113.2:49333")             # one click copies it
    assert shown["Exit"][0] == "Amsterdam, NL | 84 ms" and shown["Sign-in proxy"][0] == "up"
    assert shown["This Mac's VPN"] == ("on | blocks the Wi-Fi", "warn", "")
    down = dict(FULL_NET, tunnel="down", port=None, docker=False, forward_state="exited", proxy_up=False, exit=None, mac_vpn=False)
    shown = {b.label: (b.value, b.level) for b in pg.build_page("network", snap(row(addresses=internet), net=down), "main") if b.kind == "kv"}
    assert shown["Docker"] == ("not running", "bad") and shown["VPN tunnel"] == ("stopped", "bad")
    assert shown["Forwarded port"][0] == "waiting for Proton" and shown["Address"][0] == "not ready"
    off = {b.label: b.value for b in pg.build_page("network", snap(row(), net={"vpn_on": False}), "main") if b.kind == "kv"}
    assert off["Docker VPN"] == "not set up" and off["This Mac's VPN"] == "off"
    local = pg.build_page("network", snap(row(addresses=[("Local name", "mc-ab12.local:25565")]), net={"share_mode": "local"}), "main")
    assert any(b.label == "Local name" and b.copy == "mc-ab12.local:25565" for b in local)


def test_system_and_activity_pages(monkeypatch):
    s = snap(row(), row("modded", state="stopped", players=[]), system=system(on_battery=True, battery=15))
    blocks = pg.build_page("system", s)
    labels = {b.label: b for b in blocks}
    assert labels["CPU"].value == "12%" and labels["Memory"].value == "20.0 / 48 GB" and labels["Disk"].value == "300 GB free"
    assert labels["Network"].value == "up 12 KB/s | down 1.5 MB/s" and labels["Battery"].level == "warn"
    assert [b.label for b in blocks if b.kind == "kv" and b.level][-1] == "main"            # only servers that are up
    assert pg.build_page("system", pg.Snapshot())[0].kind == "note"
    events.add("main", "backup", "world-1.zip (40 MB, verified)")
    events.add("", "vpn", "forwarded port changed")
    shown = pg.build_page("activity", s, "main")
    recent = [b for b in shown if b.kind == "event"]
    assert [b.value for b in recent] == ["forwarded port changed", "main: world-1.zip (40 MB, verified)"]      # newest first
    assert recent[1].level == "busy" and len(recent[0].label) == 5
    assert {b.label: b.value for b in shown if b.kind == "kv"} == {"Agent": "running", "Backup (main)": "2 h ago | 6 kept"}


# ---------- the cat ----------
def cats(blocks):
    return [b.label for b in blocks if b.kind == "cat"]


def art_of(where, luck):
    """The cat a place gives for a roll of the popover's luck."""
    return cat.pick(where, luck / pg.CAT_CHANCE)


def made_for(where):
    """Every art that suits a place."""
    return {art for art, _color, _mood in cat.everything(cat.WHERE[where])}


def test_a_cat_shows_up_now_and_then_in_an_empty_corner():
    stopped = snap(row(state="stopped", players=[]))
    quiet = snap(row(players=[]))
    last = pg.CAT_CHANCE - 0.001
    assert cats(pg.build_page("overview", stopped, "main", luck=0.0)) == [art_of("stopped", 0.0)]     # a sleeping one for a stopped server
    assert cats(pg.build_page("overview", stopped, "main", luck=last)) == [art_of("stopped", last)]
    assert cats(pg.build_page("players", quiet, "main", luck=0.0)) == [art_of("quiet", 0.0)]
    assert cats(pg.build_page("players", quiet, "main", luck=last)) == [art_of("quiet", last)]
    assert cats(pg.build_page("players", stopped, "main", luck=0.0)) == [art_of("stopped", 0.0)]
    assert cats(pg.build_page("activity", quiet, "main", luck=0.0)) == [art_of("log", 0.0)]          # nothing in the log yet
    assert cats(pg.build_page("activity", quiet, "main", luck=last)) == [art_of("log", last)]
    for luck in (None, pg.CAT_CHANCE, 0.9):                                                              # no luck, or cats switched off
        for page in pg.PAGES:
            assert cats(pg.build_page(page, stopped, "main", luck)) == []
            assert cats(pg.build_page(page, quiet, "main", luck)) == []
    seen = {cats(pg.build_page("overview", stopped, "main", luck=i / 1000 * pg.CAT_CHANCE))[0] for i in range(1000)}
    assert len(seen) > 300                                                                               # a lot of different ones can turn up
    assert seen <= made_for("stopped") and any("zzZ" in art for art in seen)                             # only ones that suit a stopped server
    crashed = snap(row(state="crashed", players=[]))
    starting = snap(row(state="starting", players=[]))
    for page in ("overview", "players"):                                                                 # a crashed server gets a sad cat, a starting one a keen one
        arts = {cats(pg.build_page(page, crashed, "main", luck=i / 400 * pg.CAT_CHANCE))[0] for i in range(400)}
        assert arts <= made_for("crashed") and not arts & made_for("stopped") and any("sob" in a or "RIP" in a for a in arts), page
        arts = {cats(pg.build_page(page, starting, "main", luck=i / 400 * pg.CAT_CHANCE))[0] for i in range(400)}
        assert arts <= made_for("starting") and not arts & made_for("stopped"), page


def test_the_menu_bar_page_and_the_access_tab_have_a_free_corner_for_a_cat():
    s = snap(row(), net=dict(FULL_NET))
    for page, sub in (("settings", None), ("server", "access")):
        assert cats(pg.build_page(page, s, "main", luck=0.0, sub=sub)) == [art_of("free", 0.0)], page
        assert cats(pg.build_page(page, s, "main", luck=0.9, sub=sub)) == [] and cats(pg.build_page(page, s, "main", sub=sub)) == []
        assert pg.layout(pg.build_page(page, s, "main", luck=0.0, sub=sub))[1] <= pg.PAGE_H
    for sub in ("play", "world", "auto"):                                                                # no room there: never a cat
        assert cats(pg.build_page("server", s, "main", luck=0.0, sub=sub)) == [], sub


def test_a_cat_never_takes_the_place_of_real_information():
    busy = snap(row(), net=dict(FULL_NET))
    events.add("main", "start", "started")
    for page in pg.PAGES:                                                                      # players online, events in the log, a running server
        if page != "settings":                                                                  # (the Menu bar page has nothing but a free corner)
            assert cats(pg.build_page(page, busy, "main", luck=0.0)) == [], page
    assert cats(pg.build_page("overview", busy, "main", luck=0.0)) == [] and cats(pg.build_page("system", busy, luck=0.0)) == []


def test_the_cat_fits_beside_everything_that_is_left_on_its_page_and_is_ascii():
    for state, players in (("stopped", []), ("running", [])):
        s = snap(row(state=state, players=players), net=dict(FULL_NET))
        for page, sub in [(page, None) for page in pg.PAGES] + [("server", sub) for sub in pg.SERVER_SUBS]:
            blocks = pg.build_page(page, s, "main", luck=0.0, sub=sub)
            placed, total = pg.layout(blocks)
            assert total <= pg.PAGE_H, f"{page} with a cat is {total} points tall"
            assert not any(p.regions for p in placed if p.block.kind == "cat")                  # a cat is not a button
            for art in cats(blocks):
                assert all(32 <= ord(c) < 127 or c == "\n" for c in art) and max(map(len, art.splitlines())) <= 40
    overview, _ = pg.layout(pg.build_page("overview", snap(row(state="stopped", players=[])), "main", luck=0.0))
    assert [p.block.kind for p in overview][-2:] == ["cat", "buttons"]                         # the cat sits above the pinned buttons
    assert overview[-2].y + overview[-2].h <= overview[-1].y


def test_cats_follow_mc_cat_off_and_the_environment(monkeypatch):
    monkeypatch.delenv("MC_NO_CAT", raising=False)
    assert cat.wanted() is True
    core.save_setting("cats", False)
    assert cat.wanted() is False
    core.save_setting("cats", True)
    monkeypatch.setenv("MC_NO_CAT", "1")
    assert cat.wanted() is False and cat.enabled() is False
    assert "menubar" in cli.CAT_AFTER                                                          # and one after `mc menubar`, as after `mc start`


# ---------- the popover's frame: hotbar, cards, settings ----------
def test_the_hotbar_has_a_slot_per_page_and_spans_the_cards_below_it():
    slots = pg.hotbar()
    assert [s.arg for s in slots] == list(pg.PAGES) and all(s.action == "page" for s in slots) and len(slots) == 7
    assert abs(slots[0].x - pg.PAGE_X) < 0.01 and abs(slots[-1].x + slots[-1].w - (pg.PAGE_X + pg.PAGE_W)) < 0.01   # edge to edge with the cards
    assert all(a.x + a.w <= b.x for a, b in zip(slots, slots[1:]))                               # no slot overlaps the next
    assert pg.hit_regions(slots, slots[2].x + 3, slots[2].y + 3).arg == "network"
    assert pg.hit_regions(slots, slots[0].x - 1, slots[0].y) is None and pg.hit_regions(slots, slots[0].x, slots[0].y + pg.SLOT_H) is None
    assert {s.y for s in pg.hotbar(pg.FRAME_MULTI)} == {pg.FRAME_MULTI.hotbar_y} and pg.FRAME_MULTI.hotbar_y > pg.FRAME.hotbar_y


def test_the_footer_is_two_quiet_actions_level_with_the_cards_text():
    dashboard, quit_ = pg.footer("main")
    assert (dashboard.action, dashboard.arg, quit_.action) == ("dashboard", "main", "quit")
    assert dashboard.x == pg.PAGE_X and abs(quit_.x + quit_.w - (pg.PAGE_X + pg.PAGE_W)) < 0.01 and dashboard.x + dashboard.w < quit_.x
    assert pg.FOOTER_LABELS == ("Open Dashboard", "Quit") and dashboard.h == quit_.h == pg.FOOT_H


def test_the_bands_of_the_popover_follow_each_other_with_even_gaps():
    for f in (pg.FRAME, pg.FRAME_MULTI):
        header_bottom = f.head_y + pg.HEAD_H
        assert header_bottom < f.hotbar_y and f.hotbar_y + pg.SLOT_H < f.label_y and f.label_y + pg.LABEL_H < f.page_y
        assert f.page_y + pg.PAGE_H < f.foot_y and f.foot_y + pg.FOOT_H < f.height
        assert f.page_y + pg.PAGE_H + pg.BAND_GAP == f.foot_y and f.hotbar_y - (header_bottom if not f.multi else f.chips_y + pg.CHIP_H) == pg.BAND_GAP
    assert pg.FRAME.chips_y == pg.FRAME_MULTI.chips_y and pg.FRAME_MULTI.height - pg.FRAME.height == pg.CHIP_H + pg.BAND_GAP
    assert pg.frame(True) == pg.FRAME_MULTI and pg.frame(False) == pg.FRAME and not pg.FRAME.multi and pg.FRAME_MULTI.multi
    assert pg.PAGE_X * 2 + pg.PAGE_W == pg.POP_W and set(pg.PAGE_TITLES) == set(pg.PAGE_SYMBOLS) == set(pg.PAGES)


def test_rows_sit_in_cards_with_a_hairline_between_them():
    placed, _ = pg.layout(pg.build_page("network", snap(row(), net=dict(FULL_NET)), "main"))
    spans = pg.cards(placed)
    assert [len(lines) for _, _, lines in spans] == [1, 7]                                       # Join (2 rows), Internet play (8 rows)
    for y, h, lines in spans:
        assert h > 0 and all(y < line < y + h for line in lines)
    placed, _ = pg.layout(pg.build_page("overview", snap(row()), "main"))
    (y, h, lines), = pg.cards(placed)
    assert len(lines) == 4 and y >= placed[0].h and y + h <= placed[-1].y                        # five rows below the hero card, buttons outside
    placed, _ = pg.layout(pg.build_page("players", snap(row(players=[])), "main", luck=0.0))
    assert len(pg.cards(placed)) == 1 and all(p.block.kind in pg.CARD_KINDS for p in placed if p.y >= pg.cards(placed)[0][0] and p.block.kind != "buttons")
    assert not any(p.block.kind in pg.CARD_KINDS for p in placed if p.block.kind in ("note", "cat"))   # a note and a cat are not rows


def test_the_settings_page_switches_the_icons_own_settings():
    s = snap(row())
    toggles = [(b.label, b.value, b.tag) for b in pg.build_page("settings", s, "main") if b.kind == "toggle"]
    assert toggles == [("Show player count", "on", "menubar_count"), ("Show icon with a server or VPN", "on", "menubar"),
                       ("Cats", "on", "cats")]
    s.prefs["cats"] = False
    blocks = pg.build_page("settings", s, "main")
    assert [b.value for b in blocks if b.kind == "toggle"] == ["on", "on", "off"]
    placed, total = pg.layout(blocks)
    assert total <= pg.PAGE_H and [r.arg for p in placed for r in p.regions] == ["menubar_count", "menubar", "cats"]
    click = pg.hit(placed, 40, next(p.y for p in placed if p.block.tag == "cats") + 5)
    assert (click.action, click.arg) == ("toggle", "cats")
    assert any(b.kind == "hint" for b in blocks)


def test_toggling_a_setting_writes_it_and_only_the_icons_own_settings_can_be_toggled():
    assert menubar.prefs() == {"menubar_count": True, "menubar": True, "cats": True}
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


# ---------- depth: charts, access, the server chips ----------
def test_the_overview_opens_with_a_card_for_the_state_and_a_chart_of_the_last_hour():
    history = {"servers": {"main": {"players": [0, 1, 2, 2, 3], "mspt": [2.0, 3.0]}}, "cpu": [5, 9, 4]}
    hero = pg.build_page("overview", snap(row(), history=history), "main")[0]
    assert (hero.kind, hero.label, hero.level, hero.values, hero.tag) == ("hero", "Online", "good", (0, 1, 2, 2, 3), "players, last hour")
    assert hero.value == "26.3 Fabric | up 1h 1m"                                                  # the port is in the Join row below it
    stopped = pg.build_page("overview", snap(row(state="stopped", players=[])), "main")[0]
    assert stopped.value == "26.3 Fabric | port 25565"                                              # nothing else says it while it is off
    assert len(hero.value) <= 28                                                                    # the chart takes the right half of the card
    quiet = pg.build_page("overview", snap(row(state="stopped", players=[], uptime_s=None)), "main")[0]
    assert (quiet.label, quiet.level, quiet.values, quiet.value) == ("Stopped", "off", (), "26.3 Fabric | port 25565")
    assert pg.build_page("overview", snap(row(state="crashed", players=[])), "main")[0].level == "bad"


def test_the_hero_chart_starts_after_the_state_word_never_under_it():
    x, w, gap = pg.hero_chart(60)                                                                   # "Online": the chart keeps its place
    assert (x, x + w, gap) == (pg.HERO_CHART_X, pg.PAGE_W - pg.PAD, 1.5)
    for word_w in (140, 165.4, 180):                                                               # "Restarting in 0:40" is about 165 wide
        x, w, gap = pg.hero_chart(word_w)
        assert x >= pg.PAD + pg.HERO_DOT + word_w + pg.HERO_CHART_GAP and x + w == pg.PAGE_W - pg.PAD
        assert w >= pg.HERO_CHART_MIN and (w - gap * 29) / 30 >= 1.0                               # all 30 bars still fit, thinner gaps
    assert pg.hero_chart(pg.PAGE_W) is None                                                        # no room: the word wins, no chart


def test_the_players_page_has_an_access_card_and_a_button_that_copies_the_invite():
    blocks = pg.build_page("players", snap(row()), "main")
    kvs = {b.label: b.value for b in blocks if b.kind == "kv"}
    assert kvs == {"Whitelist": "on | 4 players", "Operators and bans": "2 ops | 1 banned"}
    button = blocks[-1].buttons[0]
    assert (blocks[-1].kind, button.label, button.action, button.arg) == ("buttons", "Copy invite for friends", "invite", "main")
    assert any(b.kind == "buttons" and b.buttons[0].action == "invite" for b in pg.build_page("players", snap(row(state="stopped")), "main"))


def test_the_activity_page_charts_the_last_hour():
    assert not [b for b in pg.build_page("activity", snap(row()), "main") if b.kind == "spark"]          # no log yet: nothing to chart against
    events.add("main", "start", "started")
    history = {"servers": {"main": {"players": [0, 2, 3], "mspt": [2.0, 4.0, 3.0]}}, "cpu": [5, 9, 4]}
    blocks = pg.build_page("activity", snap(row(), history=history), "main")
    charts = {b.label: (b.value, b.values) for b in blocks if b.kind == "spark"}
    assert charts == {"Players": ("2", (0, 2, 3)), "Tick (ms)": ("3.2", (2.0, 4.0, 3.0)), "Mac CPU": ("12%", (5, 9, 4))}
    assert pg.layout(blocks)[1] <= pg.PAGE_H


def server(name, level="good"):
    return pg.Row(name=name, state={"good": "running", "off": "stopped", "bad": "crashed"}[level], players=["x"] if level == "good" else [])


def test_there_is_a_chip_per_server_and_the_selected_one_is_lit():
    rows = [server("main"), server("modded", "off"), server("test", "bad")]
    chips = pg.server_chips(rows, "modded")
    assert [(c.label, c.level, c.on) for c in chips] == [("main", "good", False), ("modded", "off", True), ("test", "bad", False)]
    assert [c.region.arg for c in chips] == ["main", "modded", "test"] and all(c.region.action == "server" for c in chips)
    assert chips[0].region.x == pg.PAGE_X                                                                      # starts at the page margin, like everything else
    assert all(a.region.x + a.region.w < b.region.x for a, b in zip(chips, chips[1:]))
    assert pg.hit_regions([c.region for c in chips], chips[1].region.x + 3, pg.FRAME_MULTI.chips_y + 3).arg == "modded"
    assert pg.server_chips([], None) == () and [c.on for c in pg.server_chips([server("only")], "only")] == [True]
    assert [c.on for c in pg.server_chips(rows, "nonsense")] == [True, False, False]                          # unknown: the first


def test_too_many_servers_keep_the_selected_one_in_view_and_a_plus_chip_reaches_the_rest():
    rows = [server(f"server-{i}") for i in range(9)]
    for selected in ("server-0", "server-4", "server-8"):
        chips = pg.server_chips(rows, selected)
        shown = [c for c in chips if c.level]
        assert any(c.on and c.label == selected for c in shown)                                                 # the selected chip is always there
        assert chips[-1].label == f"+{9 - len(shown)}" and not chips[-1].on                                      # "+N" for the rest
        right = chips[-1].region
        assert chips[0].region.x >= pg.PAGE_X - 1 and right.x + right.w <= pg.POP_W - pg.PAGE_X + 1              # all of it fits the row
    first = pg.server_chips(rows, "server-0")
    seen, current = {"server-0"}, "server-0"
    for _ in range(9):                                                                                            # tapping "+N" walks through every server
        current = pg.server_chips(rows, current)[-1].region.arg
        seen.add(current)
    assert seen == {r.name for r in rows} and first[-1].region.arg == "server-1"
    assert pg.chip_text("a-very-long-server-name") == "a-very-lo..." and pg.chip_text("main") == "main"


# ---------- the server settings editor ----------
def editor(sub, r=None, **kw):
    return pg.build_page("server", snap(r or row(**kw)), "main", sub=sub)


def rows_of(blocks):
    return {b.label: b for b in blocks if b.kind in ("toggle", "stepper", "kv")}


def test_the_editor_has_tabs_and_a_row_per_setting_with_the_value_a_tap_would_set():
    blocks = editor("play", state="stopped", players=[])
    assert blocks[0].kind == "tabs" and [(b.label, b.arg, b.primary) for b in blocks[0].buttons] == [
        ("Play", "play", True), ("World", "world", False), ("Access", "access", False), ("Auto", "auto", False)]
    by = rows_of(blocks)
    assert list(by) == ["Difficulty", "Game mode", "PvP", "Allow flight", "Hardcore"]
    prev, nxt = by["Difficulty"].buttons                                                                          # peaceful easy normal hard
    assert (prev.arg, nxt.arg) == (pg.set_arg("main", "difficulty", "easy"), pg.set_arg("main", "difficulty", "hard"))
    assert (by["Difficulty"].value, by["Difficulty"].kind) == ("normal", "stepper")
    pvp, flight = by["PvP"], by["Allow flight"]
    assert (pvp.value, pvp.action, pvp.tag) == ("on", "set", "main\tpvp\tfalse")                                  # on now: a tap turns it off
    assert (flight.value, flight.tag) == ("off", "main\tallow-flight\ttrue")
    wrap = editor("play", row(state="stopped", players=[], settings={**SETTINGS, "difficulty": "hard"}))
    assert rows_of(wrap)["Difficulty"].buttons[1].arg == pg.set_arg("main", "difficulty", "peaceful")              # the choices wrap round
    assert [b.kind for b in blocks][-1] == "hint" and "when it starts" in blocks[-1].label


def test_whole_number_settings_step_and_stop_at_their_limits():
    by = rows_of(editor("world", state="stopped", players=[]))
    minus, plus = by["View distance"].buttons
    assert (minus.arg, plus.arg) == (pg.set_arg("main", "view-distance", 7), pg.set_arg("main", "view-distance", 9))
    assert minus.enabled and plus.enabled and by["Idle kick (min)"].buttons[1].arg == pg.set_arg("main", "player-idle-timeout", 5)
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
    assert "View distance *" in running and "Max players *" in running and "Idle kick (min)" in running      # the last has a live command
    button = editor("world")[-1].buttons[0]                                            # ... and the footnote is a button that restarts it
    assert (editor("world")[-1].kind, button.label, button.action, button.arg, button.enabled) == (
        "buttons", "Restart to apply * changes", "restart", "main", True)
    assert not editor("world", busy="backing up")[-1].buttons[0].enabled and not editor("world", countdown="stop")[-1].buttons[0].enabled
    assert editor("access")[-1].kind == "hint" and "Applied now" in editor("access")[-1].label    # nothing starred there: no button
    by = rows_of(editor("play"))
    assert "Difficulty" in by and "Difficulty *" not in by and "Game mode" in by      # these two can be applied at once
    assert "Max RAM (GB) *" in rows_of(editor("auto")) and "Garbage collector *" in rows_of(editor("auto"))
    assert "Restart after a crash" in rows_of(editor("auto"))                         # saved at once, no star
    stopped = editor("world", state="stopped", players=[])
    assert not any(b.label.endswith(" *") for b in stopped if b.kind != "hint") and "when it starts" in stopped[-1].label


def test_what_could_lock_players_out_is_shown_but_never_editable():
    access = rows_of(editor("access", state="stopped", players=[]))
    assert access["Paid accounts only"].kind == "kv" and access["Paid accounts only"].value == "false"
    assert access["Message (MOTD)"].kind == "kv" and access["Whitelist"].kind == "toggle"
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
    assert [b.kind for b in blank] == ["tabs", "note"] and blank[1].label == "Start the server once"
    assert pg.build_page("server", snap(), None)[0].label == "No servers yet"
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
    join = next(p for p in placed if p.block.label == "Join")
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
    assert a.whitelist == "on | 2 players" and a.backups == 1 and a.last_backup is not None and a.last_backup < 60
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
               "NSSegmentedControl", "NSStatusBar", "NSViewController"}
    def appkit_name(name):
        if name == "NSView":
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


def test_the_cocoa_layer_follows_the_snapshot_and_routes_clicks(cocoa, monkeypatch):
    class Quiet:
        open = False

        def __init__(self, *a):
            pass

        def start(self):
            pass

        def wake(self):
            Rec.calls.append(("woken", ()))
    monkeypatch.setattr(cocoa, "Poller", Quiet)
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
    assert ctl.header.headline == "main online | 2 players" and ctl.header.lv == "good"
    assert ctl.header.status is None and ctl.header.chips == () and ctl.geo == pg.FRAME            # one server: the headline says it all, no chip row
    kinds = [p.block.kind for p in ctl.pageview.placed]
    assert kinds[0] == "hero" and kinds[-1] == "buttons"
    Rec.calls.clear()
    ctl.deliver(snap(row()))
    assert "setImage_" not in [n for n, _ in Rec.calls]                                            # unchanged icon is not redrawn
    ctl.deliver(snap(row(state="crashed", players=[])))
    assert ctl.last_icon == ("bad", "")

    ctl.page = "network"
    ctl.deliver(snap(row(), net=dict(FULL_NET)))
    assert any(p.block.label == "Forwarded port" for p in ctl.pageview.placed)
    ctl.snap = snap(row(), row("modded", state="stopped", players=[]))
    Rec.calls.clear()
    ctl.show_popover()                                                                              # opened with two servers: room for the chip row
    assert ctl.geo == pg.FRAME_MULTI and ctl.header.geo == pg.FRAME_MULTI
    assert ("setContentSize_", ((pg.POP_W, pg.FRAME_MULTI.height),)) in Rec.calls and any(n == "setFrame_" for n, _ in Rec.calls)
    assert [(c.label, c.on) for c in ctl.header.chips] == [("main", True), ("modded", False)] and ctl.header.status == ("Online", "good")
    ctl.clicked(pg.Region(0, 0, 10, 10, "server", "modded"))                                       # a chip: the pages follow the server
    assert ctl.server == "modded" and [(c.label, c.on) for c in ctl.header.chips] == [("main", False), ("modded", True)]
    assert ctl.header.status == ("Stopped", "off") and ctl.footer.server == "modded"
    ctl.clicked(pg.Region(0, 0, 10, 10, "server", "main"))
    ctl.clicked(pg.Region(0, 0, 10, 10, "page", "players"))                                        # a slot of the hotbar
    assert ctl.page == "players" and ctl.header.page == "players" and ctl.footer.server == "main"
    ctl.clicked(pg.Region(0, 0, 10, 10, "page", "server"))                                         # the settings editor
    assert ctl.pageview.placed[0].block.kind == "tabs"
    ctl.clicked(pg.Region(0, 0, 10, 10, "sub", "world"))
    assert ctl.sub == "world" and any(p.block.label.startswith("View distance") for p in ctl.pageview.placed)
    ctl.snap.row("main").settings["view-distance"] = "8"
    ctl.clicked(pg.Region(0, 0, 10, 10, "set", pg.set_arg("main", "view-distance", "9")))         # a stepper: shown at once, saved off-thread
    assert ctl.snap.row("main").settings["view-distance"] == "9" and ran[-1] == ("set", "main\tview-distance\t9", "now")
    assert any(p.block.label.startswith("View distance") and p.block.value == "9" for p in ctl.pageview.placed)
    ctl.clicked(pg.Region(0, 0, 10, 10, "invite", "main"))
    assert ran[-1] == ("invite", "main", "now")
    ran.clear()
    ctl.clicked(pg.Region(0, 0, 10, 10, "page", "settings"))
    assert [b.block.tag for b in ctl.pageview.placed if b.block.kind == "toggle"] == ["menubar_count", "menubar", "cats"]
    ctl.clicked(pg.Region(0, 0, 10, 10, "toggle", "cats"))                                         # a toggle switch
    assert core.setting("cats") is False and ctl.snap.prefs["cats"] is False and ctl.luck is None
    assert [b.block.value for b in ctl.pageview.placed if b.block.kind == "toggle"] == ["on", "on", "off"]
    ctl.clicked(pg.Region(0, 0, 10, 10, "toggle", "menubar_count"))
    assert ctl.last_icon == (pg.level(ctl.snap), "")                                                # the number beside the icon is gone
    left = []
    ctl.quit = lambda: left.append(True)
    ctl.clicked(pg.Region(0, 0, 10, 10, "quit"))
    assert left == [True]

    ctl.snap = snap(row())
    ctl.clicked(pg.Region(0, 0, 10, 10, "copy", "203.0.113.2:49333"))
    assert copied == ["203.0.113.2:49333"] and ctl.pageview.flash == "203.0.113.2:49333" and cocoa.later[-1][0] == 1.2
    ctl.ask = lambda warning: "warn"
    ctl.clicked(pg.Region(0, 0, 10, 10, "stop", "main"))
    ctl.clicked(pg.Region(0, 0, 10, 10, "backup", "main"))
    assert ran == [("stop", "main", "warn"), ("backup", "main", "now")]
    ctl.ask = lambda warning: None                                                                # cancelled in the dialog
    ctl.clicked(pg.Region(0, 0, 10, 10, "restart", "main"))
    assert len(ran) == 2
    monkeypatch.delenv("MC_NO_CAT", raising=False)
    ctl.show_popover()
    assert ctl.luck is None                                                                       # Cats were switched off on the Settings page above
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
    pages = [f"{page}-{look}.png" for page in pg.PAGES if page != "server" for look in ("light", "dark")]
    editor = [f"server-{sub}-{look}.png" for sub in pg.SERVER_SUBS for look in ("light", "dark")]
    icons = [f"icon-{size}-{level}.png" for size in (18, 36, 128) for level in ("good", "bad")]
    assert names == sorted(pages + editor + icons) and len(files) == 26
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
    assert [r.action for r in cocoa.McHeader().regions()] == ["page"] * 7                           # and a chip per server once there are some
    assert [r.action for r in cocoa.McFooter().regions()] == ["dashboard", "quit"]
    page = cocoa.McPage()
    page.placed, _ = pg.layout(pg.build_page("overview", snap(row()), "main"))
    assert {r.action for r in page.regions()} == {"copy", "stop", "restart", "backup"}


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


def test_the_poller_ends_only_when_the_icon_should_leave(cocoa, monkeypatch):
    owner = Owner()
    poller = cocoa.Poller(owner, Gone(), False)
    monkeypatch.setattr(agent, "code_stamp", lambda: poller.stamp)
    assert poller.step(now=poller.started + 5) is True and owner.got == ["snapshot"]          # nothing is up, but it only just appeared
    assert poller.step(now=poller.started + menubar.FIRST_GRACE + 1) is False and owner.got[-1] == "quit"
    stay = cocoa.Poller(Owner(), Gone(), True)
    assert stay.step(now=stay.started + 10_000) is True                                       # `mc menubar --stay` never leaves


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
    assert args[-1] == "import mcctl.menubar_mac" and kw["cwd"] == core.ROOT and kw["env"]["PYTHONPATH"] == str(core.ROOT)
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


def test_the_popover_is_laid_out_when_it_opens_and_never_resizes_under_the_pointer(cocoa, monkeypatch):
    monkeypatch.setattr(cocoa, "Poller", type("P", (), {"__init__": lambda self, *a: None, "start": lambda self: None,
                                                        "wake": lambda self: None, "open": False}))
    monkeypatch.setattr(menubar, "Collector", lambda: None)
    ctl = cocoa.McController.alloc().init()
    ctl.setup(None, False)
    ctl.snap = snap(row())
    ctl.show_popover()
    assert ctl.geo == pg.FRAME and ctl.pageview.placed                                              # one server: the short layout
    Rec.calls.clear()
    ctl.deliver(snap(row(), row("modded", state="stopped", players=[])))                           # a second server appears while it is open
    assert ctl.geo == pg.FRAME and ctl.header.chips == () and not any(n in ("setContentSize_", "setFrame_") for n, _ in Rec.calls)
    ctl.show_popover()                                                                              # reopened: now it has room for the chips
    assert ctl.geo == pg.FRAME_MULTI and len(ctl.header.chips) == 2
    ctl.snap = snap(row())
    Rec.calls.clear()
    ctl.show_popover()
    assert ctl.geo == pg.FRAME and ("setContentSize_", ((pg.POP_W, pg.FRAME.height),)) in Rec.calls   # and back to the short one
    Rec.calls.clear()
    ctl.show_popover()
    assert not any(n in ("setContentSize_", "setFrame_") for n, _ in Rec.calls), "same layout: nothing is resized"
    assert cocoa.McHeader.geo == pg.FRAME and "frame" not in vars(cocoa.McHeader), "never shadow NSView.frame"


def test_status_says_when_the_icon_died_and_whether_the_agent_brought_it_back(capsys):
    assert menubar.status() is False and "did not leave on purpose" not in capsys.readouterr().out        # never started, or left on purpose
    now = time.time()
    _dead_icon(now)
    assert menubar.status() is False
    out = capsys.readouterr().out
    assert "did not leave on purpose" in out and "starts it again within a minute while a server" in out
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
