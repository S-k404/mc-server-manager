"""Typed events: what went wrong and what went right again, each written once."""
import time

import pytest

from mcctl import api, backups, core, events, servers


def typed(server):
    return [(e["type"], e["text"]) for e in events.recent(50, server=server) if e.get("type")]


def test_one_id_is_written_once_and_holds_nothing_secret(make_server):
    make_server("ev-a")
    said = "port 25901 is in use. Change it: mc -s ev-a set server-port 25902"
    assert events.note("ev-a", "alert", said, "start_failed", id="ev-a-1-failed")
    assert not events.note("ev-a", "crash", "other words", "crash", id="ev-a-1-failed")
    events.note("ev-a", "alert", "no route to 192.168.7.7", "start_failed")
    assert typed("ev-a") == [("start_failed", "port 25901 is in use."), ("start_failed", "no route to <ip>")]


def test_the_same_failed_start_is_not_written_over_and_over(make_server):
    make_server("ev-b")
    assert events.note("ev-b", "alert", "port taken", "start_failed")
    assert not events.note("ev-b", "alert", "port taken", "start_failed")
    events.note("ev-b", "start", "is up", "started")
    assert events.note("ev-b", "alert", "port taken", "start_failed")


def test_a_run_that_never_came_up_is_a_failed_start(make_server, monkeypatch):
    s = make_server("ev-c")
    began = time.time()
    monkeypatch.setattr(core.Server, "started_at", lambda self: began)
    servers.record_crash(s, "java.lang.OutOfMemoryError")
    servers.record_crash(s, "java.lang.OutOfMemoryError")
    assert [t for t, _ in typed("ev-c")] == ["start_failed"]
    monkeypatch.setattr(core.Server, "started_at", lambda self: began + 1)
    servers.note_up(s, events.run_id(s.name, began + 1))
    servers.record_crash(s, "boom")
    assert [t for t, _ in typed("ev-c")][1:] == ["started", "crash"]


def test_a_refusal_is_not_a_failed_start(make_server, monkeypatch):
    s = make_server("ev-d")
    monkeypatch.setattr(core.Server, "mcserve_run", lambda self: {"runtime": "native"})
    with pytest.raises(core.Refused):
        servers.start(s)
    assert typed("ev-d") == []


def test_backups_say_when_they_fail_and_when_they_work(make_server, monkeypatch):
    s = make_server("ev-e")
    (s.dir / "world").mkdir()
    (s.dir / "world" / "level.dat").write_bytes(b"x")
    made = backups.make_backup(s)
    made.write_bytes(b"not a zip")
    backups.verify(made)

    def full(*_):
        raise core.Fail("Not enough free disk space to back up 'ev-e'.")
    monkeypatch.setattr(backups, "require_disk", full)
    with pytest.raises(core.Fail):
        backups.make_backup(s)
    assert [t for t, _ in typed("ev-e")] == ["backup_ok", "backup_check_failed", "backup_failed"]


def test_mc_api_gives_the_id_and_type(make_server):
    make_server("ev-f")
    events.note("ev-f", "start", "is up", "started", id="ev-f-1798311544163-up")
    events.add("ev-f", "info", "an ordinary line")
    rows = [r for r in api.handle("events", {"world": "ev-f"})["data"]["events"] if r["world"] == "ev-f"]
    assert (rows[0]["id"], rows[0]["type"]) == ("ev-f-1798311544163-up", "started")
    assert (rows[1]["id"], rows[1]["type"]) == (None, None)
