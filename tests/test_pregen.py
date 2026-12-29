"""`mc pregen`: Chunky is installed on demand and driven through the console, and a marker says "this run of the server is
pre-generating". The console, Modrinth and the free disk space are faked; the commands Chunky is sent are recorded in order."""
import json
import time
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mcctl import core, events, mods, pregen
from mcctl.cli import app
from mcctl.core import Fail, Server
from test_moddoctor import fabric_jar, put

BUSY = "[Chunky] Task running for minecraft:overworld. Processed: 4,260 chunks (3.79%), ETA: 00:03:41"
IDLE = "[Chunky] No tasks running."
HOUR = 3600


@pytest.fixture
def con(make_server, monkeypatch):
    """A server `main` with Chunky installed and running; `con.sent` is every console command, `con.replies` what to answer
    (command -> text, '' for the rest), `con.up`/`con.started` the server's state, `con.free` the GB of free disk."""
    s = make_server("main")
    put(s, "chunky.jar", fabric_jar("chunky"))
    c = SimpleNamespace(s=s, sent=[], replies={}, up=True, started=1000.0, free=500.0, added=[])

    def run(self, command, *a, **k):
        c.sent.append(command)
        return c.replies.get(command, "")
    monkeypatch.setattr(Server, "run", run)
    monkeypatch.setattr(Server, "accepting", lambda self: c.up)
    monkeypatch.setattr(Server, "up", lambda self, sessions=None: c.up)
    monkeypatch.setattr(Server, "started_at", lambda self: c.started)
    monkeypatch.setattr(core, "free_gb", lambda path: c.free)

    def add(srv, names, _seen=None, notes=False):
        c.added.append(list(names))
        put(srv, "chunky.jar", fabric_jar("chunky"))
    monkeypatch.setattr(mods, "add", add)
    return c


def marker(s):
    return json.loads((s.state_dir / "pregen.json").read_text())


# ---------- start ----------
def test_start_centres_on_spawn_sets_the_radius_then_starts_and_leaves_a_marker(con):
    reply = pregen.start(con.s, 1500)
    assert con.sent == ["chunky spawn", "chunky radius 1500", "chunky start"]
    m = marker(con.s)
    assert m["run"] == 1000.0 and m["radius"] == 1500 and abs(m["since"] - time.time()) < 60
    assert pregen.running(con.s) and reply == "(no reply)"
    assert "pre-generation started: 1500 blocks around spawn" in events.recent(1)[0]["text"]


def test_the_default_radius_is_2000(con):
    pregen.start(con.s)
    assert "chunky radius 2000" in con.sent and marker(con.s)["radius"] == 2000


@pytest.mark.parametrize("bad", [99, 30001, "abc", "1.5", "-5", ""])
def test_a_bad_radius_sends_nothing(con, bad):
    with pytest.raises(Fail):
        pregen.start(con.s, bad)
    assert con.sent == [] and not (con.s.state_dir / "pregen.json").exists()


def test_the_radius_limits_are_allowed(con):
    pregen.start(con.s, 100)
    con.replies["chunky progress"] = IDLE                          # the first one's marker is still there, but its task is over
    pregen.start(con.s, 30000)
    assert "chunky radius 100" in con.sent and "chunky radius 30000" in con.sent and marker(con.s)["radius"] == 30000


def test_a_started_task_whose_progress_cannot_be_read_is_not_started_twice(con):
    pregen.start(con.s, 1000)
    con.sent.clear()                                               # no reply to `chunky progress`: not a guess to build on
    with pytest.raises(Fail, match="already running"):
        pregen.start(con.s, 1000)
    assert con.sent == ["chunky progress"]


def test_the_disk_estimate_is_chunks_times_15_kb_and_a_half_again(con):
    assert pregen.estimate(2000) == (62500, 62500 * 15 * 1024)
    assert pregen.estimate(1000)[0] == 15625
    con.free = 1.2                                                  # 2000 blocks: 0.9 GB of chunks, 1.4 GB wanted
    with pytest.raises(Fail, match="Not enough free disk space to pre-generate the world"):
        pregen.start(con.s, 2000)
    assert con.sent == [] and not (con.s.state_dir / "pregen.json").exists()
    con.free = 1.5
    pregen.start(con.s, 2000)
    assert "chunky start" in con.sent


def test_a_server_that_is_not_running_is_refused(con):
    con.up = False
    for call in (pregen.start, pregen.status, pregen.pause, pregen.resume, pregen.cancel):
        with pytest.raises(Fail, match="is not running"):
            call(con.s)
    assert con.sent == []


def test_a_server_that_does_not_know_chunky_yet_is_told_to_restart_and_records_nothing(con):
    con.replies["chunky spawn"] = "Unknown or incomplete command, see below for error"
    with pytest.raises(Fail, match="restart"):
        pregen.start(con.s, 1000)
    assert con.sent == ["chunky spawn"] and not (con.s.state_dir / "pregen.json").exists() and not pregen.running(con.s)


def test_a_second_start_is_refused_while_the_first_is_running_but_not_once_it_has_finished(con):
    pregen.start(con.s, 1000)
    con.sent.clear()
    con.replies["chunky progress"] = BUSY
    with pytest.raises(Fail, match="already running"):
        pregen.start(con.s, 3000)
    assert con.sent == ["chunky progress"]
    con.sent.clear()
    con.replies["chunky progress"] = IDLE                          # the marker was stale: the task had finished
    pregen.start(con.s, 3000)
    assert con.sent == ["chunky progress", "chunky spawn", "chunky radius 3000", "chunky start"] and marker(con.s)["radius"] == 3000


# ---------- running() ----------
def test_running_needs_a_marker_for_this_run_of_the_server_under_a_day_old(con):
    s = con.s
    assert not pregen.running(s)                                    # no marker
    pregen.start(s, 1000)
    since = marker(s)["since"]
    assert pregen.running(s, now=since + 23 * HOUR)
    assert not pregen.running(s, now=since + 24 * HOUR)             # a day: stale
    assert not pregen.running(s, now=since - 5)                     # a clock that went backwards: not believed
    con.started = 2000.0                                            # the server restarted: Chunky does not carry on by itself
    assert not pregen.running(s, now=since + 60)


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"run": null, "since": 1}', '{"run": 1000.0}', '{"run": 1000.0, "since": "x"}',
                                  '{"run": 1000.0, "since": true}'])
def test_a_damaged_marker_means_not_running(con, text):
    con.s.state_dir.mkdir(exist_ok=True)
    (con.s.state_dir / "pregen.json").write_text(text)
    assert not pregen.running(con.s)


# ---------- status / pause / resume / cancel ----------
def test_status_shows_chunkys_reply_and_a_finished_task_drops_the_marker(con):
    pregen.start(con.s, 1000)
    con.sent.clear()
    con.replies["chunky progress"] = BUSY
    assert pregen.status(con.s) == BUSY and pregen.running(con.s) and con.sent == ["chunky progress"]
    con.replies["chunky progress"] = IDLE
    assert pregen.status(con.s) == IDLE
    assert not (con.s.state_dir / "pregen.json").exists() and not pregen.running(con.s)


def test_status_of_a_server_without_chunky_says_to_restart(con):
    con.replies["chunky progress"] = "Unknown or incomplete command"
    with pytest.raises(Fail, match="restart"):
        pregen.status(con.s)


def test_only_the_read_only_chunky_command_may_be_retried():
    assert core.is_idempotent("chunky progress")
    for command in ("chunky start", "chunky spawn", "chunky radius 2000", "chunky pause", "chunky continue", "chunky cancel", "chunky confirm"):
        assert not core.is_idempotent(command)


def test_pause_stops_the_task_and_lets_an_empty_server_idle_again(con):
    pregen.start(con.s, 1000)
    con.sent.clear()
    pregen.pause(con.s)
    assert con.sent == ["chunky pause"] and not pregen.running(con.s) and not (con.s.state_dir / "pregen.json").exists()


def test_resume_continues_and_writes_the_marker_for_this_run(con):
    pregen.start(con.s, 1500)
    pregen.pause(con.s)
    con.started = 2000.0                                            # even after a restart: Chunky keeps its progress on disk
    con.sent.clear()
    pregen.resume(con.s)
    assert con.sent == ["chunky continue"]
    assert marker(con.s)["run"] == 2000.0 and marker(con.s)["radius"] is None and pregen.running(con.s)


def test_resume_keeps_the_radius_of_a_marker_that_is_still_there(con):
    pregen.start(con.s, 1500)
    pregen.resume(con.s)
    assert marker(con.s)["radius"] == 1500


def test_resume_with_nothing_to_continue_leaves_no_marker(con):
    con.replies["chunky continue"] = IDLE
    assert pregen.resume(con.s) == IDLE and not (con.s.state_dir / "pregen.json").exists()


def test_cancel_asks_chunky_twice_and_forgets_the_run(con):
    pregen.start(con.s, 1000)
    con.sent.clear()
    pregen.cancel(con.s)
    assert con.sent == ["chunky cancel", "chunky confirm"] and not pregen.running(con.s)
    assert "pre-generation cancelled" in events.recent(1)[0]["text"]


def test_cancel_with_no_task_does_not_confirm_anything(con):
    pregen.start(con.s, 1000)
    con.sent.clear()
    con.replies["chunky cancel"] = IDLE
    assert pregen.cancel(con.s) == IDLE
    assert con.sent == ["chunky cancel"] and not (con.s.state_dir / "pregen.json").exists()


# ---------- installing Chunky ----------
def test_ensure_installs_a_missing_chunky_and_says_the_server_must_load_it(con):
    for jar in con.s.mods_dir.glob("chunky.jar"):
        jar.unlink()
    assert not pregen.installed(con.s)
    assert pregen.ensure(con.s) is False and con.added == [["chunky"]] and pregen.installed(con.s)
    assert pregen.ensure(con.s) is True and con.added == [["chunky"]]          # already there: nothing asked


def test_ensure_notices_the_slug_mc_installed_it_under(con):
    for jar in con.s.mods_dir.glob("chunky.jar"):
        jar.unlink()
    put(con.s, "x.jar", fabric_jar("something-else"))
    mods.write_lock(con.s, {"p": mods.ModEntry("p", "chunky", "Chunky", "v", "1", "x.jar", "0" * 40)}, [])
    assert pregen.installed(con.s) and pregen.ensure(con.s) is True and con.added == []


def test_ensure_refuses_vanilla_with_one_sentence_and_installs_nothing(make_server, con):
    plain = make_server("plain", loader="vanilla", port=25570)
    with pytest.raises(Fail, match="Vanilla can't load mods"):
        pregen.ensure(plain)
    assert con.added == []


def test_ensure_does_not_claim_success_when_the_download_did_not_land(con, monkeypatch):
    for jar in con.s.mods_dir.glob("chunky.jar"):
        jar.unlink()
    monkeypatch.setattr(mods, "add", lambda *a, **k: None)                     # Modrinth had no build: add() only warned
    with pytest.raises(Fail, match="did not install"):
        pregen.ensure(con.s)


# ---------- the command ----------
def run(*args):
    return CliRunner().invoke(app, ["-s", "main", "pregen", *args])


def test_the_command_starts_and_says_the_size_and_where_to_follow_it(con):
    out = run("start", "--radius", "1000")
    assert out.exit_code == 0, out.output
    assert con.sent == ["chunky spawn", "chunky radius 1000", "chunky start"]
    text = " ".join(out.output.split())                                          # the console wraps lines
    assert "15,625 chunks" in text and "pre-generating 1000 blocks around spawn" in text
    assert "nobody plays" in text and "mc -s main pregen status" in text


def test_the_command_refuses_a_radius_outside_the_range(con):
    for bad in ("50", "99999"):
        out = run("start", "--radius", bad)
        assert out.exit_code != 0 and "Radius must be between 100 and 30000" in str(out.exception)
    assert con.sent == []


def test_the_command_installs_chunky_and_asks_for_a_restart_before_it_can_start(con):
    for jar in con.s.mods_dir.glob("chunky.jar"):
        jar.unlink()
    out = run("start")
    assert out.exit_code == 0, out.output
    assert con.added == [["chunky"]] and con.sent == []                         # the running server has not loaded it yet
    text = " ".join(out.output.split())
    assert "mc -s main restart" in text and "pregen start --radius 2000" in text


def test_the_command_installs_chunky_for_a_stopped_server_and_says_to_start_it(con):
    for jar in con.s.mods_dir.glob("chunky.jar"):
        jar.unlink()
    con.up = False
    out = run("start")
    text = " ".join(out.output.split())
    assert out.exit_code == 0 and con.added == [["chunky"]] and "mc -s main start" in text and "restart" not in text.lower()


def test_status_prints_the_reply_as_it_is_even_with_brackets(con):
    con.replies["chunky progress"] = BUSY
    out = run("status")
    assert out.exit_code == 0 and BUSY in " ".join(out.output.split())           # "[Chunky]" is not eaten as markup


def test_pause_resume_and_cancel_commands(con):
    assert run("start", "--radius", "1000").exit_code == 0
    con.sent.clear()
    for word in ("pause", "resume", "cancel"):
        assert run(word).exit_code == 0
    assert con.sent == ["chunky pause", "chunky continue", "chunky cancel", "chunky confirm"]


def test_a_vanilla_server_gets_the_reason_and_the_command_fails_cleanly(make_server, con):
    make_server("plain", loader="vanilla", port=25570)
    out = CliRunner().invoke(app, ["-s", "plain", "pregen", "start"])
    assert out.exit_code != 0 and "Vanilla can't load mods" in str(out.exception)
