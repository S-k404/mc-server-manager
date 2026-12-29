"""Idle stop: an empty server is stopped after `idle_stop` minutes so an unattended Mac doesn't run its battery flat."""
import json

import pytest

from mcctl import agent, config, countdown, events, idle, pregen, settings_schema
from mcctl.core import Fail, Server

NOBODY = "There are 0 of a max of 20 players online: "
TWO = "There are 2 of a max of 20 players online: Alice, Bob"


@pytest.fixture
def room(make_server, monkeypatch):
    """A running server whose player list the test controls: room.reply, room.accepting, room.started."""
    s = make_server(idle_stop=30)

    class Room:
        server = s
        reply = NOBODY
        accepting = True
        started = 1000.0
        scheduled = []
    r = Room()
    monkeypatch.setattr(Server, "accepting", lambda self: r.accepting)
    monkeypatch.setattr(Server, "run", lambda self, cmd, *a, **k: r.reply)
    monkeypatch.setattr(Server, "started_at", lambda self: r.started)
    real = countdown.schedule

    def schedule(srv, action, secs, spawn=True):
        r.scheduled.append((action, secs))
        return real(srv, action, secs, spawn=False)           # the real plan file, never a detached process
    r.scheduled = []
    monkeypatch.setattr(idle.countdown, "schedule", schedule)
    monkeypatch.setattr(idle.countdown, "announce", lambda *a: None)
    return r


MIN = 60


def test_off_by_default_and_never_touches_state(make_server):
    s = make_server()
    assert s.inst.idle_stop == 0
    st = {}
    assert idle.check(s, st, now=1000.0) == "" and st == {}


def test_counts_from_the_first_empty_look_then_schedules_one_stop(room):
    s, st = room.server, {}
    assert idle.check(s, st, now=1000.0) == "" and st["empty_since"] == 1000.0
    assert idle.check(s, st, now=1000.0 + 29 * MIN) == "" and not room.scheduled
    said = idle.check(s, st, now=1000.0 + 30 * MIN)
    assert said == "nobody has been on for 30 minutes: stopping to save battery"
    assert room.scheduled == [("stop", idle.WARNING)]
    plan = countdown.pending(s)
    assert plan["action"] == "stop" and st["idle_plan"] == plan["id"]
    assert idle.check(s, st, now=1000.0 + 31 * MIN) == "" and len(room.scheduled) == 1        # not again while it counts down
    assert any(e["kind"] == "info" and "stopping to save battery" in e["text"] for e in events.recent(10, server=s.name))


def test_a_player_resets_the_clock(room):
    s, st = room.server, {}
    idle.check(s, st, now=1000.0)
    room.reply = TWO
    assert idle.check(s, st, now=1000.0 + 25 * MIN) == "" and "empty_since" not in st
    room.reply = NOBODY
    idle.check(s, st, now=1000.0 + 26 * MIN)
    assert idle.check(s, st, now=1000.0 + 55 * MIN) == "" and not room.scheduled              # 29 minutes since they left
    assert idle.check(s, st, now=1000.0 + 56 * MIN) != ""


def test_a_player_who_joins_during_the_countdown_calls_it_off(room, monkeypatch):
    s, st = room.server, {}
    said = []
    monkeypatch.setattr(Server, "run", lambda self, cmd, *a, **k: said.append(cmd) or room.reply)
    idle.check(s, st, now=1000.0)
    idle.check(s, st, now=1000.0 + 30 * MIN)
    assert countdown.pending(s)
    room.reply = TWO
    assert idle.check(s, st, now=1000.0 + 31 * MIN) == ""
    assert countdown.pending(s) is None and "idle_plan" not in st and "empty_since" not in st
    assert any("was cancelled" in c for c in said)                                              # the players are told
    assert any("a player joined" in e["text"] for e in events.recent(10, server=s.name))
    room.reply = NOBODY
    idle.check(s, st, now=1000.0 + 32 * MIN)
    assert idle.check(s, st, now=1000.0 + 61 * MIN) == "" and len(room.scheduled) == 1          # counts again from scratch


def test_a_server_that_cannot_say_is_never_counted_as_empty(room):
    s, st = room.server, {}
    idle.check(s, st, now=1000.0)
    room.accepting = False                                       # still starting, or hung
    assert idle.check(s, st, now=1000.0 + 90 * MIN) == "" and "empty_since" not in st
    room.accepting, room.reply = True, "Unknown or incomplete command"
    assert idle.check(s, st, now=1000.0 + 91 * MIN) == "" and "empty_since" not in st
    assert not room.scheduled


def test_someone_elses_countdown_is_left_alone(room):
    s, st = room.server, {}
    theirs = countdown.schedule(s, "restart", 120, spawn=False)
    idle.check(s, st, now=1000.0)
    room.reply = TWO
    assert idle.check(s, st, now=1000.0 + 40 * MIN) == ""
    assert countdown.pending(s)["id"] == theirs["id"] and room.scheduled == [("restart", 120)]   # not cancelled by a player, nothing added


def test_a_new_run_of_the_server_counts_from_its_own_start(room):
    s, st = room.server, {}
    idle.check(s, st, now=1000.0)
    room.started = 1000.0 + 29 * MIN                              # restarted (scheduled restart) between two passes
    assert idle.check(s, st, now=1000.0 + 31 * MIN) == "" and st["empty_since"] == 1000.0 + 31 * MIN
    assert not room.scheduled


def test_turning_it_off_cancels_its_own_pending_stop_only(room):
    s, st = room.server, {}
    idle.check(s, st, now=1000.0)
    idle.check(s, st, now=1000.0 + 30 * MIN)
    assert countdown.pending(s)
    s.update(idle_stop=0)
    assert idle.check(s, st, now=1000.0 + 31 * MIN) == ""
    assert countdown.pending(s) is None and not st.get("idle_plan")
    other = countdown.schedule(s, "stop", 120, spawn=False)                                     # a person's own stop survives
    idle.check(s, st, now=1000.0 + 32 * MIN)
    assert countdown.pending(s)["id"] == other["id"]


def pregenerating(room, now=1000.0):
    """Leave the marker `mc pregen start` leaves for this run of the room's server."""
    pregen._remember(room.server, 2000, now=now)


def test_a_server_that_is_pre_generating_is_never_stopped_for_being_empty(room):
    s, st = room.server, {}
    pregenerating(room)
    assert idle.check(s, st, now=1000.0) == "" and "empty_since" not in st
    assert idle.check(s, st, now=1000.0 + 90 * MIN) == "" and not room.scheduled and countdown.pending(s) is None


def test_the_count_starts_when_the_pre_generation_is_over(room):
    s, st = room.server, {}
    pregenerating(room)
    idle.check(s, st, now=1000.0 + 20 * MIN)
    (s.state_dir / "pregen.json").unlink()                                                     # status/cancel dropped the marker
    assert idle.check(s, st, now=1000.0 + 40 * MIN) == "" and st["empty_since"] == 1000.0 + 40 * MIN
    assert idle.check(s, st, now=1000.0 + 69 * MIN) == "" and not room.scheduled               # 29 minutes after it ended
    assert idle.check(s, st, now=1000.0 + 70 * MIN) != ""


def test_a_marker_from_an_earlier_run_does_not_hold_the_server_up(room):
    s, st = room.server, {}
    pregenerating(room)
    room.started = 5000.0                                                                      # the server restarted: Chunky stopped with it
    idle.check(s, st, now=5000.0)
    assert idle.check(s, st, now=5000.0 + 30 * MIN) != ""


def test_a_marker_a_day_old_does_not_hold_the_server_up(room):
    s, st = room.server, {}
    pregenerating(room)
    assert idle.check(s, st, now=1000.0 + 23 * 3600) == "" and "empty_since" not in st
    assert idle.check(s, st, now=1000.0 + 25 * 3600) == "" and st["empty_since"] == 1000.0 + 25 * 3600       # stale: counted from here
    assert idle.check(s, st, now=1000.0 + 25 * 3600 + 30 * MIN) != ""


def test_starting_a_pre_generation_calls_off_the_idle_stop_that_was_counting_down(room):
    s, st = room.server, {}
    idle.check(s, st, now=1000.0)
    idle.check(s, st, now=1000.0 + 30 * MIN)
    assert countdown.pending(s) and st["idle_plan"]
    pregenerating(room, now=1000.0 + 30 * MIN)
    assert idle.check(s, st, now=1000.0 + 31 * MIN) == ""
    assert countdown.pending(s) is None and "idle_plan" not in st and "empty_since" not in st
    assert any("a pre-generation is running" in e["text"] for e in events.recent(10, server=s.name))


def test_someone_elses_countdown_still_wins_over_a_pre_generation(room):
    s, st = room.server, {}
    theirs = countdown.schedule(s, "restart", 120, spawn=False)
    pregenerating(room)
    assert idle.check(s, st, now=1000.0) == "" and countdown.pending(s)["id"] == theirs["id"]


def test_the_agent_notifies_when_it_starts_the_stop(room, monkeypatch):
    s = room.server
    monkeypatch.setattr(Server, "state", lambda self: "running")
    sent = []
    monkeypatch.setattr(agent, "notify", lambda title, msg: sent.append((title, msg)))
    monkeypatch.setattr(agent, "watch_joins", lambda *a: None)
    st = {}
    agent.reconcile(s, st, False, 1000.0)
    assert not sent
    agent.reconcile(s, st, False, 1000.0 + 30 * MIN)
    assert sent == [(f"'{s.name}' is stopping",
                     f"Nobody has been on for 30 minutes: stopping to save battery. Cancel: mc -s {s.name} cancel")]


def test_a_stopped_server_is_not_looked_at(make_server, monkeypatch):
    s = make_server(idle_stop=5)
    monkeypatch.setattr(Server, "state", lambda self: "stopped")
    monkeypatch.setattr(idle, "check", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    agent.reconcile(s, {}, False, 1000.0)


def test_setting_validates_and_is_saved(make_server):
    s = make_server()
    assert settings_schema.apply(s, "idle_stop", "45") == "saved" and s.inst.idle_stop == 45
    assert settings_schema.current(s, settings_schema.BY_KEY["idle_stop"]) == "45"
    for bad in ("-1", "1441", "soon"):
        with pytest.raises(Fail):
            settings_schema.apply(s, "idle_stop", bad)
    settings_schema.apply(s, "idle_stop", "0")
    assert s.inst.idle_stop == 0


def test_config_rejects_a_negative_value_and_old_files_load_with_it_off(tmp_path):
    p = tmp_path / "instance.json"
    p.write_text(json.dumps({"name": "x", "mc_version": "26.3", "schema": 3}))
    assert config.load(p).idle_stop == 0
    p.write_text(json.dumps({"name": "x", "mc_version": "26.3", "schema": 3, "idle_stop": -5}))
    with pytest.raises(config.ConfigError):
        config.load(p)
