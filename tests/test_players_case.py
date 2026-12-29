"""Player names are case-insensitive for people: the whitelist, ops and bans never hold one player twice, and a name typed in
the wrong case finds the entry (and goes to the server) in the spelling the server already knows."""
import json
import urllib.error

import pytest

from mcctl import cli, players
from mcctl.core import Server


@pytest.fixture(autouse=True)
def no_mojang(monkeypatch):
    """No test here reaches Mojang: every name is "not a paid account"."""
    def fail(url, data=None):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(players, "http", fail)


def write(s, file, data):
    (s.dir / file).write_text(json.dumps(data))


def read(s, file):
    return json.loads((s.dir / file).read_text())


def test_adding_in_another_case_uses_the_known_spelling_and_never_duplicates(make_server):
    s = make_server()
    write(s, "usercache.json", [{"name": "Steve", "uuid": players.offline_uuid("Steve")}])
    players.whitelist_add(s, ["steve"])
    players.whitelist_add(s, ["STEVE"])
    players.whitelist_add(s, ["Steve"])
    assert read(s, "whitelist.json") == [{"uuid": players.offline_uuid("Steve"), "name": "Steve"}]


def test_adding_an_unknown_name_keeps_the_spelling_typed(make_server):
    s = make_server()
    players.whitelist_add(s, ["NewKid"])
    players.whitelist_add(s, ["newkid"])                  # same player, nothing else knows another spelling: one entry
    entries = read(s, "whitelist.json")
    assert len(entries) == 1 and entries[0]["name"].lower() == "newkid"


def test_removing_in_any_case_removes_every_spelling(make_server):
    s = make_server()
    write(s, "whitelist.json", [{"uuid": players.offline_uuid("Steve"), "name": "Steve"},
                                {"uuid": players.offline_uuid("steve"), "name": "steve"},
                                {"uuid": players.offline_uuid("Alex"), "name": "Alex"}])
    players.whitelist_remove(s, ["sTeVe"])
    assert [e["name"] for e in read(s, "whitelist.json")] == ["Alex"]


def test_removing_someone_who_is_not_listed_changes_nothing_and_says_so(make_server, capsys):
    s = make_server()
    write(s, "whitelist.json", [{"uuid": players.offline_uuid("Alex"), "name": "Alex"}])
    players.whitelist_remove(s, ["Ghost"])
    out = capsys.readouterr().out
    assert "Ghost is not on the whitelist" in out and "Removed" not in out
    assert [e["name"] for e in read(s, "whitelist.json")] == ["Alex"]


def test_ops_use_the_same_matching(make_server):
    s = make_server()
    write(s, "ops.json", [{"uuid": players.offline_uuid("BuIlder1"), "name": "BuIlder1", "level": 4}])
    players.op(s, ["builder1"])
    assert len(read(s, "ops.json")) == 1
    players.deop(s, ["BUILDER1"])
    assert read(s, "ops.json") == []


def test_a_hand_edited_list_with_junk_in_it_does_not_crash(make_server):
    s = make_server()
    write(s, "whitelist.json", ["Steve", 7, {"name": "Alex"}, {"uuid": "x"}, {"name": 5}])
    players.whitelist_add(s, ["Bob"])
    assert {e.get("name") for e in read(s, "whitelist.json")} == {"Alex", None, 5, "Bob"}
    assert "Alex" in players.roster(s) and "Bob" in players.roster(s)


def test_a_running_online_mode_server_gets_the_known_spelling(make_server, monkeypatch):
    s = make_server(props={"online-mode": "true"})
    write(s, "usercache.json", [{"name": "Player", "uuid": "11111111-2222-3333-4444-555555555555"}])
    sent = []
    monkeypatch.setattr(Server, "accepting", lambda self: True)
    monkeypatch.setattr(Server, "run_and_show", lambda self, cmd, wait=1.5: sent.append(cmd))
    players.whitelist_add(s, ["player", "Stranger"])
    players.whitelist_remove(s, ["PlaYER"])
    players.op(s, ["player"])
    players.deop(s, ["PlaYER"])
    assert sent == ["whitelist add Player", "whitelist add Stranger", "whitelist remove Player", "op Player", "deop Player"]


def test_a_running_offline_server_has_its_file_written_in_the_known_spelling_and_reloaded(make_server, monkeypatch):
    s = make_server()
    write(s, "usercache.json", [{"name": "Player", "uuid": players.offline_uuid("Player")}])
    sent = []
    monkeypatch.setattr(Server, "up", lambda self: True)
    monkeypatch.setattr(Server, "accepting", lambda self: True)
    monkeypatch.setattr(Server, "run_and_show", lambda self, cmd, wait=1.5: sent.append(cmd))
    players.whitelist_add(s, ["player"])
    players.whitelist_add(s, ["PlaYER"])
    assert read(s, "whitelist.json") == [{"uuid": players.offline_uuid("Player"), "name": "Player"}]
    players.whitelist_remove(s, ["plaYer"])
    assert read(s, "whitelist.json") == [] and sent == ["whitelist reload"] * 3


def test_kick_ban_and_pardon_use_the_known_spelling(make_server, monkeypatch):
    s = make_server()
    write(s, "usercache.json", [{"name": "Steve", "uuid": "u"}])
    sent = []
    monkeypatch.setattr(Server, "require_up", lambda self: None)
    monkeypatch.setattr(Server, "up", lambda self, sessions=None: True)               # a RUNNING server: bans go through the console
    monkeypatch.setattr(Server, "accepting", lambda self: True)
    monkeypatch.setattr(Server, "run_and_show", lambda self, cmd, wait=1.5: sent.append(cmd))
    players.kick(s, "steve", "bye")
    players.ban(s, "STEVE", "x")
    players.unban(s, "sTeVe")
    assert sent == ["kick Steve bye", "ban Steve x", "pardon Steve"]


def test_the_roster_has_one_row_per_player_whatever_case_each_list_used(make_server, monkeypatch):
    s = make_server()
    write(s, "usercache.json", [{"name": "Steve", "uuid": "u"}])
    write(s, "ops.json", [{"name": "steve", "uuid": "u", "level": 4}])
    write(s, "whitelist.json", [{"name": "STEVE", "uuid": "u"}])
    write(s, "banned-players.json", [{"name": "Griefer", "uuid": "g"}])
    s.log_path.parent.mkdir(parents=True, exist_ok=True)
    s.log_path.write_text("[11:00:00] [Server thread/INFO]: STEVE left the game\n")
    monkeypatch.setattr(players, "online", lambda srv: ["sTeVe"])
    r = players.roster(s)
    assert list(r) == ["Griefer", "sTeVe"]                # the online spelling wins, one row for Steve
    assert r["sTeVe"] == {"online": True, "op": True, "whitelisted": True, "banned": False, "last_left": "11:00:00"}
    assert r["Griefer"]["banned"] and not r["Griefer"]["op"]


def test_details_find_the_player_in_any_case(make_server, monkeypatch):
    s = make_server()
    write(s, "usercache.json", [{"name": "Steve", "uuid": "11111111-2222-3333-4444-555555555555"}])
    write(s, "ops.json", [{"name": "Steve", "uuid": "u", "level": 4}])
    write(s, "whitelist.json", [{"name": "Steve", "uuid": "u"}])
    write(s, "banned-players.json", [{"name": "Steve", "reason": "r", "created": "", "source": ""}])
    monkeypatch.setattr(players, "online", lambda srv: ["STEVE"])
    monkeypatch.setattr(players.game, "where", lambda srv, name: None)
    d = players.details(s, "steve")
    assert d["name"] == "STEVE" and d["online"] and d["op"] and d["whitelisted"] and d["ban"]["reason"] == "r"
    assert d["uuid"] == "11111111-2222-3333-4444-555555555555"


def test_the_whitelist_listing_survives_an_entry_without_a_name(make_server, monkeypatch, capsys):
    s = make_server()
    write(s, "whitelist.json", [{"name": "zed"}, {"uuid": "x"}, {"name": "Alex"}, {"name": "[red]x"}])
    monkeypatch.setattr(cli, "one", lambda: s)
    cli.wl_default(type("Ctx", (), {"invoked_subcommand": None})())
    out = capsys.readouterr().out
    assert out.index("Alex") < out.index("zed") and "[red]x" in out and "(on, 3)" in out


def test_an_invalid_name_is_still_refused(make_server):
    from mcctl.core import Fail
    s = make_server()
    with pytest.raises(Fail):
        players.whitelist_add(s, ["bad name"])
