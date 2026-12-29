"""Moderation: bans while the server is stopped or running, temporary bans, IP bans, the blocklist, whitelist files, access modes."""
import json
import re
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mcctl import agent, alerts, core, moderation, platform, players
from mcctl.cli import app
from mcctl.core import Fail

VANILLA_TIME = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}$")


@pytest.fixture
def box(make_server, monkeypatch):
    """A server that is stopped until `box.up = True`; its console records what it is sent."""
    s = make_server("a", props={"online-mode": "false", "motd": "Hello there"})
    w = SimpleNamespace(server=s, up=False, sent=[], online=[])
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: w.up)
    monkeypatch.setattr(core.Server, "accepting", lambda self: w.up)

    def run(self, command, wait=1.5, timeout=None):
        w.sent.append(command)
        return "There are 0 of a max of 20 players online:" if command == "list" else ""

    monkeypatch.setattr(core.Server, "run", run)
    monkeypatch.setattr(core.Server, "run_and_show", lambda self, command, wait=1.5: w.sent.append(command) or "")
    monkeypatch.setattr(agent, "agent_installed", lambda: True)

    def no_mojang(url, data=None):                                   # tests never ask Mojang: no paid account has any of these names
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(players, "http", no_mojang)
    return w


def read(s, file):
    return json.loads((s.dir / file).read_text())


# ---------- durations and the vanilla time ----------
def test_durations():
    assert moderation.parse_duration("30m") == 1800 and moderation.parse_duration("3d") == 3 * 86400
    assert moderation.parse_duration("2w") == 14 * 86400 and moderation.parse_duration("forever") is None
    for bad in ("", "soon", "5", "0m", "1s", "99999d"):
        with pytest.raises(Fail):
            moderation.parse_duration(bad)
    assert moderation.looks_like_duration("3d") and moderation.looks_like_duration("forever")
    assert not moderation.looks_like_duration("griefing") and not moderation.looks_like_duration("")


def test_the_time_format_is_the_one_vanilla_writes_and_reads_back():
    text = moderation.stamp(1_700_000_000)
    assert VANILLA_TIME.match(text)
    assert moderation.parse_stamp(text) == 1_700_000_000
    assert moderation.parse_stamp("forever") is None and moderation.parse_stamp("tomorrow") is None


# ---------- bans of a stopped server ----------
def test_a_ban_while_stopped_is_written_the_way_vanilla_does(box):
    moderation.ban(box.server, "Griefer", None, "broke the spawn")
    (e,) = read(box.server, "banned-players.json")
    assert set(e) == {"uuid", "name", "created", "source", "expires", "reason"}
    assert e["name"] == "Griefer" and e["uuid"] == players.offline_uuid("Griefer") and e["source"] == "mc"
    assert e["expires"] == "forever" and e["reason"] == "broke the spawn" and VANILLA_TIME.match(e["created"])


def test_a_temporary_ban_while_stopped_carries_its_own_expiry(box):
    moderation.ban(box.server, "Griefer", "3d")
    (e,) = read(box.server, "banned-players.json")
    assert VANILLA_TIME.match(e["expires"]) and abs(moderation.parse_stamp(e["expires"]) - (time.time() + 3 * 86400)) < 5
    assert moderation.tempbans(box.server) == []                    # vanilla enforces this one itself


def test_banning_twice_replaces_the_entry_and_unban_removes_it(box):
    moderation.ban(box.server, "Griefer", "1d", "first")
    moderation.ban(box.server, "griefer", None, "second")           # other capitals: still the same player
    (e,) = read(box.server, "banned-players.json")
    assert e["reason"] == "second" and e["expires"] == "forever"
    moderation.unban(box.server, "GRIEFER")
    assert read(box.server, "banned-players.json") == []


def test_a_name_that_is_not_a_name_never_reaches_a_file_or_console(box):
    with pytest.raises(Fail):
        moderation.ban(box.server, "bad name; op me")
    assert not (box.server.dir / "banned-players.json").exists() and box.sent == []


# ---------- bans of a running server ----------
def test_a_ban_while_running_uses_the_console(box):
    box.up = True
    moderation.ban(box.server, "Griefer", None, "spam")
    assert box.sent == ["ban Griefer spam"] and not (box.server.dir / "banned-players.json").exists()


def test_a_temporary_ban_while_running_is_remembered_and_lifted_by_the_sweep(box):
    box.up = True
    moderation.ban(box.server, "Griefer", "30m")
    (note,) = moderation.tempbans(box.server)
    assert note["name"] == "Griefer" and abs(note["until"] - (time.time() + 1800)) < 5
    assert moderation.sweep(box.server, now=time.time() + 60) == []              # not yet
    assert moderation.sweep(box.server, now=time.time() + 1900) == ["Griefer"]
    assert box.sent[-1] == "pardon Griefer" and moderation.tempbans(box.server) == []


def test_the_sweep_edits_the_file_of_a_stopped_server_and_logs_it(box):
    box.up = True
    moderation.ban(box.server, "Griefer", "30m")
    box.up = False
    write = [{"uuid": "x", "name": "Griefer", "created": "c", "source": "mc", "expires": "forever", "reason": ""}]
    (box.server.dir / "banned-players.json").write_text(json.dumps(write))
    assert moderation.sweep(box.server, now=time.time() + 4000) == ["Griefer"]
    assert read(box.server, "banned-players.json") == []
    from mcctl import events
    assert any("temporary ban of Griefer ended" in e["text"] for e in events.recent(10))


def test_the_sweep_leaves_a_starting_server_for_the_next_pass(box, monkeypatch):
    box.up = True
    moderation.ban(box.server, "Griefer", "30m")
    monkeypatch.setattr(core.Server, "accepting", lambda self: False)            # up, but not answering yet
    assert moderation.sweep(box.server, now=time.time() + 4000) == []
    assert len(moderation.tempbans(box.server)) == 1


def test_the_sweep_skips_a_server_that_is_busy(box):
    box.up = True
    moderation.ban(box.server, "Griefer", "30m")
    # a lock held by ANOTHER process is what Busy means (the same thread would be re-entrant), so hold it from a subprocess
    import subprocess
    import sys
    lock = platform.lock_path(box.server.dir / ".mc-lock", core.ROOT)
    lock.parent.mkdir(exist_ok=True)
    holder = subprocess.Popen([sys.executable, "-c", f"import time; from mcctl import platform; f=open({str(lock)!r},'w'); "
                               "platform.lock_fd(f.fileno(), blocking=True); print('held', flush=True); time.sleep(20)"],
                              cwd=Path(__file__).resolve().parent.parent, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert moderation.sweep(box.server, now=time.time() + 4000) == []
        assert len(moderation.tempbans(box.server)) == 1
    finally:
        holder.kill()


def test_the_ban_list_shows_how_long_is_left(box):
    moderation.ban(box.server, "Griefer", "3d", "x")
    moderation.ban(box.server, "Forever", None, "y")
    rows = {n: left for n, _, left in moderation.ban_rows(box.server)}
    assert rows["Forever"] == "forever" and rows["Griefer"].endswith("left")
    assert moderation.ban_rows(box.server, now=time.time() + 5 * 86400) == [("Forever", "y", "forever")]    # the 3 days are over


# ---------- IP bans ----------
LOGIN = "[12:00:01] [Server thread/INFO]: Griefer[/203.0.113.9:51234] logged in with entity id 12 at (0.0, 64.0, 0.0)\n"


def test_ip_ban_of_a_player_uses_the_address_they_logged_in_from(box):
    box.server.log_path.parent.mkdir(parents=True)
    box.server.log_path.write_text(LOGIN)
    assert moderation.ban_ip(box.server, "Griefer", "spam") == "203.0.113.9"
    (e,) = read(box.server, "banned-ips.json")
    assert e["ip"] == "203.0.113.9" and e["expires"] == "forever" and VANILLA_TIME.match(e["created"])
    moderation.unban_ip(box.server, "203.0.113.9")
    assert read(box.server, "banned-ips.json") == []


def test_ip_ban_while_running_uses_the_console(box):
    box.up = True
    moderation.ban_ip(box.server, "198.51.100.4", "bots")
    assert box.sent == ["ban-ip 198.51.100.4 bots"]


def test_ip_ban_is_refused_in_hidden_mode(box):
    core.save_setting("share_mode", "hidden")
    with pytest.raises(Fail) as e:
        moderation.ban_ip(box.server, "203.0.113.9")
    assert "hidden" in str(e.value) and not (box.server.dir / "banned-ips.json").exists()


def test_ip_ban_refuses_addresses_that_would_lock_out_everyone(box):
    for bad in ("127.0.0.1", "0.0.0.0", "224.0.0.1", "not-an-ip", "999.1.1.1"):
        with pytest.raises(Fail):
            moderation.ban_ip(box.server, bad)


def test_ip_ban_of_a_player_without_a_record_says_so(box):
    with pytest.raises(Fail) as e:
        moderation.ban_ip(box.server, "Nobody")
    assert "mc ban-ip 1.2.3.4" in str(e.value)


# ---------- the blocklist ----------
def test_blocklist_add_remove_and_validation(box):
    moderation.block_add(box.server, "^admin")
    moderation.block_add(box.server, "^admin")                                  # twice is once
    assert moderation.blocklist(box.server) == ["^admin"]
    for bad in ("", "(unclosed", "x" * 300):
        with pytest.raises(Fail):
            moderation.block_add(box.server, bad)
    with pytest.raises(Fail):
        moderation.block_remove(box.server, "^nothing")
    moderation.block_remove(box.server, "^admin")
    assert moderation.blocklist(box.server) == []


def test_a_blocked_name_is_banned_on_join(box):
    box.up = True
    moderation.block_add(box.server, "^admin")
    told = []
    assert moderation.enforce(box.server, "Admin_Steve", say=lambda *a: told.append(a)) == "^admin"
    assert box.sent == ["ban Admin_Steve Blocked name"] and told and told[0][0] == "alert"
    box.sent.clear()
    assert moderation.enforce(box.server, "Steve") is None and box.sent == []


def test_the_agent_bans_a_blocked_name_it_sees_join(box, monkeypatch):
    box.up = True
    moderation.block_add(box.server, "^admin")
    box.server.log_path.parent.mkdir(parents=True)
    box.server.log_path.write_text("[12:00:02] [Server thread/INFO]: Admin_Steve joined the game\n"
                                   "[12:00:03] [Server thread/INFO]: Steve joined the game\n")
    delivered = []
    monkeypatch.setattr(alerts, "deliver", lambda level, server, text, log: delivered.append(text))
    monkeypatch.setattr(alerts, "send_webhook", lambda *a, **k: None)
    agent.watch_joins(box.server, {"log_pos": 0})
    assert box.sent == ["ban Admin_Steve Blocked name"] and any("Admin_Steve" in d for d in delivered)


def test_a_blocklist_pattern_that_cannot_run_is_ignored_not_fatal(box):
    from mcctl.atomic import write_json_atomic
    box.server.state_dir.mkdir(exist_ok=True)
    write_json_atomic(box.server.state_dir / "blocklist.json", ["(broken", "^bad"])
    assert moderation.blocked_by(box.server, "bad_guy") == "^bad"


# ---------- whitelist files ----------
def test_whitelist_import_skips_bad_lines_and_says_which(box, tmp_path):
    f = tmp_path / "names.txt"
    f.write_text("# friends\nSteve\n\nAlex  # my cousin\nnot a name!\nsteve\nWayTooLongNameForMinecraft\n")
    good, bad = moderation.whitelist_import(box.server, f)
    assert good == ["Steve", "Alex"] and len(bad) == 2 and "line 5" in bad[0]
    assert sorted(e["name"] for e in read(box.server, "whitelist.json")) == ["Alex", "Steve"]


def test_whitelist_import_refuses_a_missing_or_huge_file(box, tmp_path):
    with pytest.raises(Fail):
        moderation.whitelist_import(box.server, tmp_path / "nope.txt")
    big = tmp_path / "big.txt"
    big.write_text("a\n" * 60_000)
    with pytest.raises(Fail):
        moderation.whitelist_import(box.server, big)


def test_whitelist_export_round_trips(box, tmp_path):
    players.whitelist_add(box.server, ["Steve", "alex"])
    out = tmp_path / "out.txt"
    text = moderation.whitelist_export(box.server, out)
    assert text == "alex\nSteve\n" and out.read_text() == text


# ---------- access modes ----------
def test_maintenance_round_trip(box):
    s = box.server
    assert moderation.access_mode(s) == "open" or moderation.access_mode(s) == "whitelist"
    s.set_prop("white-list", "false")
    assert moderation.access_mode(s) == "open"
    moderation.set_access(s, "maintenance")
    assert moderation.access_mode(s) == "maintenance"
    assert s.prop("white-list") == "true" and s.prop("motd") == "[maintenance] Hello there"
    moderation.set_access(s, "open")
    assert moderation.access_mode(s) == "open" and s.prop("white-list") == "false" and s.prop("motd") == "Hello there"
    assert not (s.state_dir / "access.json").exists()


def test_maintenance_twice_does_not_stack_the_tag_and_keeps_the_first_state(box):
    s = box.server
    s.set_prop("white-list", "false")
    moderation.set_access(s, "maintenance")
    moderation.set_access(s, "maintenance")
    assert s.prop("motd") == "[maintenance] Hello there"
    moderation.set_access(s, "whitelist")
    assert s.prop("white-list") == "true" and s.prop("motd") == "Hello there"


def test_maintenance_sends_non_operators_away(box, monkeypatch):
    s = box.server
    box.up = True
    (s.dir / "ops.json").write_text(json.dumps([{"uuid": "u", "name": "Boss", "level": 4}]))
    monkeypatch.setattr(players, "online", lambda srv: ["Boss", "Guest"])
    moderation.set_access(s, "maintenance")
    kicks = [c for c in box.sent if c.startswith("kick")]
    assert len(kicks) == 1 and kicks[0].startswith("kick Guest ")


def test_an_unknown_access_mode_is_refused(box):
    with pytest.raises(Fail):
        moderation.set_access(box.server, "party")


# ---------- the commands ----------
def test_ban_command_reads_an_optional_length(box):
    runner = CliRunner()
    assert runner.invoke(app, ["-s", "a", "ban", "Griefer", "3d", "broke", "the", "spawn"]).exit_code == 0
    (e,) = read(box.server, "banned-players.json")
    assert e["reason"] == "broke the spawn" and e["expires"] != "forever"
    assert runner.invoke(app, ["-s", "a", "ban", "Other", "no", "reason", "length"]).exit_code == 0
    assert [x for x in read(box.server, "banned-players.json") if x["name"] == "Other"][0]["reason"] == "no reason length"
    out = runner.invoke(app, ["-s", "a", "bans"]).output
    assert "Griefer" in out and "left" in out and "Other" in out and "forever" in out


def test_access_and_blocklist_commands(box):
    runner = CliRunner()
    assert "access:" in runner.invoke(app, ["-s", "a", "access"]).output
    assert runner.invoke(app, ["-s", "a", "access", "maintenance"]).exit_code == 0
    assert "maintenance" in runner.invoke(app, ["-s", "a", "access"]).output
    assert runner.invoke(app, ["-s", "a", "blocklist", "add", "^admin"]).exit_code == 0
    assert "^admin" in runner.invoke(app, ["-s", "a", "blocklist"]).output
    assert runner.invoke(app, ["-s", "a", "blocklist", "remove", "^admin"]).exit_code == 0
