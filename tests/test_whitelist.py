"""Whitelist add/remove: offline-mode servers get the UUIDs players really join with, also while running."""
import json
import urllib.error

from mcctl import players
from mcctl.core import Server

PAID = "069a79f4-44e9-4726-a5be-fca90e38aaf5"


def no_mojang(monkeypatch):
    def fail(url, data=None):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    monkeypatch.setattr(players, "http", fail)


def running(monkeypatch, sent, up=True):
    monkeypatch.setattr(Server, "up", lambda self: up)
    monkeypatch.setattr(Server, "accepting", lambda self: up)
    monkeypatch.setattr(Server, "run_and_show", lambda self, cmd, wait=1.5: sent.append(cmd) or "")


def wl(s):
    return {(e["name"], e["uuid"]) for e in s.json_list("whitelist.json")}


def test_offline_running_writes_file_and_reloads(make_server, monkeypatch):
    s = make_server()                                       # online-mode=false
    no_mojang(monkeypatch)
    sent = []
    running(monkeypatch, sent)
    players.whitelist_add(s, ["Friend"])
    assert sent == ["whitelist reload"]                     # never the server's own `whitelist add` (Mojang lookup)
    assert wl(s) == {("Friend", players.offline_uuid("Friend"))}
    players.whitelist_remove(s, ["friend"])
    assert wl(s) == set() and sent == ["whitelist reload"] * 2


def test_offline_mends_paid_only_entry_and_keeps_paid_id(make_server, monkeypatch):
    s = make_server()
    (s.dir / "whitelist.json").write_text(json.dumps([{"uuid": PAID, "name": "Notch"}]))   # what `whitelist add` saved
    (s.dir / "usercache.json").write_text(json.dumps([{"name": "Notch", "uuid": PAID}]))
    no_mojang(monkeypatch)
    running(monkeypatch, [], up=False)
    assert players.whitelist_problems(s) == ["Notch"]
    players.whitelist_add(s, ["notch"])
    assert wl(s) == {("notch", players.offline_uuid("notch")), ("Notch", PAID)}
    assert players.whitelist_problems(s) == []


def test_offline_uses_the_spelling_the_player_joined_with(make_server, monkeypatch):
    s = make_server()
    (s.dir / "usercache.json").write_text(json.dumps([{"name": "ExamplePlayer", "uuid": players.offline_uuid("ExamplePlayer")}]))
    no_mojang(monkeypatch)
    running(monkeypatch, [], up=False)
    players.whitelist_add(s, ["exampleplayer"])
    assert wl(s) == {("ExamplePlayer", players.offline_uuid("ExamplePlayer"))}


def test_online_mode_running_uses_server_command(make_server, monkeypatch):
    s = make_server(props={"online-mode": "true"})
    sent = []
    running(monkeypatch, sent)
    players.whitelist_add(s, ["Notch"])
    assert sent == ["whitelist add Notch"] and wl(s) == set()


def test_online_mode_stopped_uses_mojang_id(make_server, monkeypatch):
    s = make_server(props={"online-mode": "true"})
    monkeypatch.setattr(players, "http", lambda url, data=None: {"id": PAID.replace("-", ""), "name": "Notch"})
    running(monkeypatch, [], up=False)
    players.whitelist_add(s, ["notch"])
    assert wl(s) == {("Notch", PAID)}


def test_cli_bare_name_means_add(make_server, monkeypatch):
    from typer.testing import CliRunner
    from mcctl.cli import app
    make_server()
    added = []
    monkeypatch.setattr(players, "whitelist_add", lambda s, names: added.append(names))
    r = CliRunner().invoke(app, ["whitelist", "dogo", "Steve"])
    assert r.exit_code == 0, r.output
    assert added == [["dogo", "Steve"]]
    assert CliRunner().invoke(app, ["whitelist", "add", "dogo"]).exit_code == 0 and added[-1] == ["dogo"]
    typo = CliRunner().invoke(app, ["whitelist", "remvoe", "dogo"])
    assert typo.exit_code != 0 and "remove" in typo.output and len(added) == 2


def test_cli_bare_whitelist_still_lists(make_server, monkeypatch):
    from typer.testing import CliRunner
    from mcctl.cli import app
    s = make_server()
    (s.dir / "whitelist.json").write_text(json.dumps([{"uuid": players.offline_uuid("dogo"), "name": "dogo"}]))
    r = CliRunner().invoke(app, ["whitelist"])
    assert r.exit_code == 0 and "dogo" in r.output and "(on, 1)" in r.output
