"""Small features ported from the unmerged branches: tell the game when the internet address changes, mc private / mc lan, mods doctor --fix --now."""
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mcctl import alerts, core, moddoctor, servers, share, vpn
from mcctl.cli import app
from mcctl.core import Fail


@pytest.fixture
def live(make_server, monkeypatch):
    s = make_server("main")
    w = SimpleNamespace(server=s, up=True, sent=[])
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: w.up)
    monkeypatch.setattr(core.Server, "accepting", lambda self: w.up)
    monkeypatch.setattr(core.Server, "run", lambda self, command, wait=1.5, timeout=None: w.sent.append(command) or "")
    return w


# ---------- the address, said in the game ----------
def test_players_are_told_the_new_address(live):
    assert alerts.announce_address(live.server, "203.0.113.5:43318")
    assert live.sent == ["say The internet address changed to 203.0.113.5:43318. If you lose the connection, use it to come back."]


@pytest.mark.parametrize("addr", ["", None, "nonsense", "1.2.3.4", "1.2.3.4:99999999", "1.2.3.4:5\nop Steve", "a b:1", "x;op:1"])
def test_only_a_plain_host_and_port_is_ever_written_into_the_game(live, addr):
    assert not alerts.announce_address(live.server, addr) and live.sent == []


def test_a_server_that_is_not_answering_hears_nothing(live):
    live.up = False
    assert not alerts.announce_address(live.server, "203.0.113.5:43318") and live.sent == []
    assert not alerts.announce_address(None, "203.0.113.5:43318")


def test_a_changed_address_is_announced_by_the_check(live, monkeypatch):
    monkeypatch.setattr(vpn, "enabled", lambda: True)
    monkeypatch.setattr(vpn, "forward_server", lambda: "main")
    state = {}
    assert alerts.check_vpn(state, 1000, "203.0.113.1:1000") == [] and live.sent == []             # the first sighting says nothing
    [(level, _, text)] = alerts.check_vpn(state, 2000, "203.0.113.2:2000")
    assert level == "info" and "203.0.113.2:2000" in text
    assert live.sent == ["say The internet address changed to 203.0.113.2:2000. If you lose the connection, use it to come back."]
    live.sent.clear()
    alerts.check_vpn(state, 3000, "")                                                              # lost: nothing is said in the game
    alerts.check_vpn(state, 4000, "203.0.113.3:3000")                                              # back: nothing either (it is not a change)
    assert live.sent == []


def test_a_chat_that_cannot_be_reached_never_breaks_the_alert(live, monkeypatch):
    monkeypatch.setattr(vpn, "enabled", lambda: True)
    monkeypatch.setattr(vpn, "forward_server", lambda: "main")
    monkeypatch.setattr(core.Server, "run", lambda self, *a, **k: (_ for _ in ()).throw(Fail("console gone")))
    state = {}
    alerts.check_vpn(state, 1000, "203.0.113.1:1000")
    [(level, _, text)] = alerts.check_vpn(state, 2000, "203.0.113.2:2000")
    assert level == "info"


# ---------- mc private / mc lan ----------
@pytest.mark.parametrize("command,mode", [("private", "hidden"), ("lan", "local")])
def test_private_and_lan_choose_the_share_mode(command, mode, monkeypatch):
    seen = []
    monkeypatch.setattr(share, "set_mode", lambda choice, say=None: seen.append(choice) or [])
    r = CliRunner().invoke(app, [command])
    assert r.exit_code == 0 and seen == [mode]


# ---------- fix a running server's mods ----------
@pytest.fixture
def fixing(live, monkeypatch):
    order = []
    monkeypatch.setattr(servers, "stop", lambda s, **k: (order.append("stop"), setattr(live, "up", False)))
    monkeypatch.setattr(servers, "start", lambda s, **k: (order.append("start"), setattr(live, "up", True)))
    monkeypatch.setattr(moddoctor, "fix", lambda s: (order.append("fix"), (["installed lib"], []))[1])
    live.order = order
    return live


def test_fix_now_warns_stops_fixes_and_starts_again(fixing):
    slept = []
    done, left = moddoctor.fix_now(fixing.server, 20, sleep=slept.append)
    assert fixing.sent == ["say Fixing mods: the server restarts in 20 seconds."] and slept == [20]
    assert fixing.order == ["stop", "fix", "start"] and done == ["installed lib"] and fixing.up


def test_fix_now_on_a_stopped_server_does_not_start_it(fixing):
    fixing.up = False
    moddoctor.fix_now(fixing.server, sleep=lambda s: None)
    assert fixing.order == ["fix"] and not fixing.up and fixing.sent == []


def test_the_server_comes_back_even_if_the_fix_fails(fixing, monkeypatch):
    monkeypatch.setattr(moddoctor, "fix", lambda s: (fixing.order.append("fix"), (_ for _ in ()).throw(Fail("Modrinth down")))[1])
    with pytest.raises(Fail, match="Modrinth down"):
        moddoctor.fix_now(fixing.server, sleep=lambda s: None)
    assert fixing.order == ["stop", "fix", "start"] and fixing.up


def test_now_needs_fix(live):
    r = CliRunner().invoke(app, ["-s", "main", "mods", "doctor", "--now"])
    assert r.exit_code != 0 and "--now goes with --fix" in str(r.exception)


def test_the_doctor_command_uses_fix_now_with_now(fixing, monkeypatch):
    called = []
    monkeypatch.setattr(moddoctor, "fix_now", lambda s: called.append("now") or (["installed lib"], []))
    r = CliRunner().invoke(app, ["-s", "main", "mods", "doctor", "--fix", "--now"])
    assert r.exit_code == 0 and called == ["now"] and "Fixed 1 thing" in r.output
