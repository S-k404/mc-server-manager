"""`mc stop` must stop, `mc kill` must really end the process, and `mc fix all` / `mc fix auto` repair the mods. All offline."""
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest
from typer.testing import CliRunner

from mcctl import agent, backups, cli, core, moddoctor, modconfig, repair, servers
from mcctl.cli import app
from mcctl.core import Fail


@pytest.fixture
def live(make_server, monkeypatch):
    """A server whose console obeys: `stop` makes it go down. `live.obey = False` makes it ignore the command."""
    s = make_server("a")
    w = SimpleNamespace(server=s, up=True, obey=True, sent=[], slept=0, killed=[])
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: w.up if self.name == "a" else False)
    monkeypatch.setattr(core.Server, "accepting", lambda self: w.up)

    def run(self, command, wait=1.5, timeout=None):
        w.sent.append(("run", command))
        if command == "stop" and w.obey:
            w.up = False
        return ""

    def send(self, command):
        w.sent.append(("send", command))
        if command == "stop" and w.obey:
            w.up = False

    monkeypatch.setattr(core.Server, "run", run)
    monkeypatch.setattr(core.Server, "send", send)
    monkeypatch.setattr(servers.time, "sleep", lambda secs: setattr(w, "slept", w.slept + 1))
    monkeypatch.setattr(servers, "STOP_GRACE", 6)
    monkeypatch.setattr(servers, "STOP_RESEND", 2)
    return w


# ---------- stop ----------
def test_stop_stops_the_server(live):
    servers.stop(live.server)
    assert live.up is False and ("run", "stop") in live.sent and live.server.inst.desired == "stopped"


def test_a_backup_that_fails_does_not_keep_the_server_running(live, monkeypatch):
    """The reported bug: no disk space for the backup made `mc stop` give up and leave the server up."""
    live.server.update(autobackup=True)

    def boom(*a, **k):
        raise Fail("Not enough free disk space to back up 'a'.")

    monkeypatch.setattr(backups, "make_backup", boom)
    servers.stop(live.server)
    assert live.up is False


def test_any_error_from_the_backup_is_survived_too(live, monkeypatch):
    live.server.update(autobackup=True)
    monkeypatch.setattr(backups, "make_backup", lambda s: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    servers.stop(live.server)
    assert live.up is False


def test_stop_is_said_again_while_the_server_stays_up(live):
    live.obey = False
    with pytest.raises(Fail):
        servers.stop(live.server)
    assert ("send", "stop") in live.sent                       # the console got it again, not only the first time


def test_a_server_that_will_not_stop_is_reported_with_the_way_out(live):
    live.obey = False
    with pytest.raises(Fail) as e:
        servers.stop(live.server)
    assert "stop --force" in str(e.value) and "kill" in str(e.value)


def test_force_ends_a_server_that_will_not_stop(live, monkeypatch):
    live.obey = False
    monkeypatch.setattr(servers, "kill", lambda s: (live.killed.append(s.name), setattr(live, "up", False)))
    servers.stop(live.server, force=True)
    assert live.killed == ["a"] and live.up is False


def test_force_is_not_used_when_the_server_stops_by_itself(live, monkeypatch):
    monkeypatch.setattr(servers, "kill", lambda s: pytest.fail("a server that stopped must not be killed"))
    servers.stop(live.server, force=True)


# ---------- kill ----------
def test_end_processes_kills_what_ignores_the_hang_up():
    """tmux's kill-session only hangs up; a stuck JVM keeps the port and the world. The leftovers must be killed."""
    child = subprocess.Popen([sys.executable, "-c", "import signal,time; "                                # Windows has no SIGHUP
                              "[signal.signal(getattr(signal, n), signal.SIG_IGN) for n in ('SIGHUP', 'SIGTERM') if hasattr(signal, n)]; "
                              "time.sleep(60)"])
    try:
        left = servers.end_processes([psutil.Process(child.pid)], grace=0.3)
        assert left == [] and child.wait(timeout=5) is not None
    finally:
        child.kill()


def test_end_processes_with_nothing_to_end():
    assert servers.end_processes([]) == []


def test_kill_collects_the_processes_before_the_session_goes_and_ends_them(live, monkeypatch):
    order = []
    monkeypatch.setattr(servers.platform, "IS_WIN", False)         # the tmux way of ending a server
    monkeypatch.setattr(core.Server, "pane_processes", lambda self: order.append("collect") or ["proc"])
    monkeypatch.setattr(servers, "tmux", lambda *a, **k: order.append("tmux " + a[0]) or setattr(live, "up", False))
    monkeypatch.setattr(servers, "end_processes", lambda procs: order.append(f"end {procs}") or [])
    servers.kill(live.server)
    assert order == ["collect", "tmux kill-session", "end ['proc']"]


def test_kill_says_so_when_a_process_cannot_be_ended(live, monkeypatch):
    monkeypatch.setattr(servers.platform, "IS_WIN", False)
    monkeypatch.setattr(core.Server, "pane_processes", lambda self: ["proc"])
    monkeypatch.setattr(servers, "tmux", lambda *a, **k: None)
    monkeypatch.setattr(servers, "end_processes", lambda procs: [SimpleNamespace(pid=4242)])
    with pytest.raises(Fail) as e:
        servers.kill(live.server)
    assert "4242" in str(e.value)


def test_pane_processes_is_empty_without_a_session(make_server):
    assert make_server("zz").pane_processes() == []            # tests have no tmux: no session, no processes


# ---------- the commands ----------
def test_down_stops_the_others_when_one_will_not_stop(make_server, monkeypatch):
    make_server("a"), make_server("b", port=25566)
    seen = []

    def fake_stop(s, backup=None, wait=True, force=False):
        seen.append((s.name, force))
        if s.name == "a":
            raise Fail("did not stop")

    monkeypatch.setattr(servers, "stop", fake_stop)
    r = CliRunner().invoke(app, ["down", "all"])
    assert seen == [("a", False), ("b", False)]                  # b was still stopped
    assert r.exit_code == 1 and "Not everything stopped" in str(r.exception) and "a: did not stop" in r.output


def test_stop_force_reaches_the_server(make_server, monkeypatch):
    make_server("a")
    seen = []
    monkeypatch.setattr(servers, "stop", lambda s, backup=None, wait=True, force=False: seen.append(force))
    assert CliRunner().invoke(app, ["-s", "a", "stop", "--force"]).exit_code == 0
    assert CliRunner().invoke(app, ["-s", "a", "stop"]).exit_code == 0
    assert seen == [True, False]


def test_kill_all_force_stops_every_server(make_server, monkeypatch):
    make_server("a"), make_server("b", port=25566)
    seen = []
    monkeypatch.setattr(servers, "kill", lambda s: seen.append(s.name))
    r = CliRunner().invoke(app, ["kill", "all", "--yes"])
    assert r.exit_code == 0 and seen == ["a", "b"]


# ---------- mc fix all ----------
@pytest.fixture
def modded(make_server, monkeypatch):
    s = make_server("main")
    w = SimpleNamespace(server=s, up=False, problems=True, fixed=[])
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: w.up)
    monkeypatch.setattr(core.Server, "state", lambda self, sessions=None: "running" if w.up else "stopped")
    finding = SimpleNamespace(level="error", message="Needy needs lib", action=("install", "lib"), steps=())
    monkeypatch.setattr(moddoctor, "check", lambda srv, *a, **k: [finding] if w.problems else [])
    monkeypatch.setattr(moddoctor, "fix", lambda srv: (w.fixed.append(srv.name) or setattr(w, "problems", False) or ["installed lib"], []))
    monkeypatch.setattr(modconfig, "check", lambda srv: [])
    monkeypatch.setattr(repair.share, "bonjour_ensure", lambda: None)
    monkeypatch.setattr(repair.vpn, "enabled", lambda: False)
    monkeypatch.setattr(repair.voice, "servers_using_voice", lambda: [])
    return w


def test_plain_fix_only_reports_mod_problems(modded):
    steps = repair.run(start_servers=False, say=lambda m: None)
    assert modded.fixed == [] and any("mod problem" in st.what and st.ok is None for st in steps)


def test_fix_all_repairs_the_mods_of_a_stopped_server(modded):
    steps = repair.run(start_servers=False, say=lambda m: None, fix_mods=True)
    assert modded.fixed == ["main"]
    assert any(st.ok is True and st.what == "Mods on 'main': mods: installed lib" for st in steps)
    assert not any("mod problem" in st.what for st in steps)    # fixed, so nothing left to report


def test_fix_all_does_not_touch_a_running_server(modded):
    modded.up = True
    steps = repair.run(start_servers=False, say=lambda m: None, fix_mods=True)
    assert modded.fixed == []
    note = next(st for st in steps if "running" in st.what and "mod problems" in st.what)
    assert note.ok is None and "stop" in note.fix


def test_fix_all_command_exists_and_plain_fix_still_works(modded, monkeypatch):
    seen = []
    real = repair.run
    monkeypatch.setattr(repair, "run", lambda **kw: seen.append(kw.get("fix_mods")) or real(**kw))
    assert CliRunner().invoke(app, ["fix", "--no-start"]).exit_code == 0
    assert CliRunner().invoke(app, ["fix", "all", "--no-start"]).exit_code == 0
    assert seen == [False, True]


# ---------- mc fix auto ----------
def test_fix_auto_switches_the_setting(make_server):
    runner = CliRunner()
    assert "off" in runner.invoke(app, ["fix", "auto"]).output
    assert not repair.auto_enabled()
    assert runner.invoke(app, ["fix", "auto", "on"]).exit_code == 0 and repair.auto_enabled()
    assert "on" in runner.invoke(app, ["fix", "auto"]).output
    assert runner.invoke(app, ["fix", "auto", "off"]).exit_code == 0 and not repair.auto_enabled()
    assert runner.invoke(app, ["fix", "auto", "maybe"]).exit_code == 1


def test_auto_repairs_only_stopped_servers_and_survives_a_bad_one(modded, make_server, monkeypatch):
    other = make_server("other", port=25570)
    calls = []

    def fake(s):
        calls.append(s.name)
        if s.name == "other":
            raise RuntimeError("unreadable jar")
        return ["mods: installed lib"]

    monkeypatch.setattr(repair, "repair_mods", fake)
    out = repair.auto([modded.server, other])
    assert calls == ["main", "other"]
    assert out[0] == ("main", "mods: installed lib") and "RuntimeError" in out[1][1]
    modded.up = True
    assert repair.auto([modded.server]) == [] and calls == ["main", "other"]    # running: not even looked at


def test_the_agent_repairs_mods_only_when_asked_and_not_too_often(make_server, monkeypatch):
    runs = []
    monkeypatch.setattr(repair, "auto", lambda current: runs.append(1) or [("main", "mods: installed lib")])
    monkeypatch.setattr(agent, "record_metrics", lambda state, now: None)
    state = {}
    agent.tick(state, now=10_000)
    assert runs == []                                            # off by default
    core.save_setting("auto_fix", True)
    agent.tick(state, now=20_000)
    agent.tick(state, now=20_030)
    assert len(runs) == 1                                        # the second pass is too soon
    agent.tick(state, now=20_000 + repair.AUTO_EVERY + 1)
    assert len(runs) == 2


def test_repair_mods_refuses_a_running_server(modded):
    modded.up = True
    with pytest.raises(Fail):
        repair.repair_mods(modded.server)


# ---------- stop_each progress bar ----------
def test_stop_each_displays_progress_bar_for_multiple_servers(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total, status))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed, status))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(servers, "stop", lambda s, **kw: events.append(("stop", s.name)))

    failed = cli.stop_each([s1, s2])
    assert failed == []
    assert events[0] == ("start", "Stopping servers", 2, "Stopping 'srv1'...")
    assert ("stop", "srv1") in events
    assert ("stop", "srv2") in events
    assert events[-1] == ("finish", "All servers stopped.")


def test_stop_each_progress_bar_handles_failure(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    def fake_stop(s, **kw):
        if s.name == "srv1":
            raise Fail("hung process")

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(servers, "stop", fake_stop)

    failed = cli.stop_each([s1, s2])
    assert len(failed) == 1 and "srv1: hung process" in failed[0]
    assert any("srv1: hung process" in e[1] for e in events if e[0] == "print")
    assert events[-1] == ("finish", "Stopped with errors.")


def test_rich_reporter_batch_progress_intercepts_stop_dots():
    r = cli.RichReporter()
    r._batch = True
    r._progress = SimpleNamespace(
        console=SimpleNamespace(print=lambda *a, **k: None),
        update=lambda *a, **k: None,
        refresh=lambda: setattr(r, "_refreshed", True),
    )
    r._task_id = 1
    r.progress("Stopping 'srv1' (saving world)")
    r.progress(".")
    assert getattr(r, "_refreshed", False) is True


def test_start_each_progress_bar_runs_and_reports(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total, status))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed, status))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(servers, "start", lambda s: events.append(("server_start", s.name)))

    failed = cli.start_each([s1, s2])
    assert failed == []
    assert events[0] == ("start", "Starting servers", 2, "Starting 'srv1'...")
    assert ("server_start", "srv1") in events
    assert ("server_start", "srv2") in events
    assert events[-1] == ("finish", "All servers started.")


def test_start_each_progress_bar_handles_failure(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    def fake_start(s):
        if s.name == "srv1":
            raise Fail("port conflict")

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(servers, "start", fake_start)

    failed = cli.start_each([s1, s2])
    assert len(failed) == 1 and "srv1: port conflict" in failed[0]
    assert any("srv1: port conflict" in e[1] for e in events if e[0] == "print")
    assert events[-1] == ("finish", "Started with errors.")


def test_restart_each_progress_bar_runs_and_reports(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total, status))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed, status))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(servers, "restart", lambda s: events.append(("restart", s.name)))

    failed = cli.restart_each([s1, s2])
    assert failed == []
    assert events[0] == ("start", "Restarting servers", 2, "Restarting 'srv1'...")
    assert ("restart", "srv1") in events
    assert ("restart", "srv2") in events
    assert events[-1] == ("finish", "All servers restarted.")


def test_backup_each_progress_bar_runs_and_reports(make_server, monkeypatch):
    s1, s2 = make_server("srv1"), make_server("srv2", port=25566)
    monkeypatch.setattr(type(cli.console), "is_terminal", property(lambda self: True))
    events = []

    class TrackReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            events.append(("start", desc, total, status))
        def batch_update(self, completed=None, advance=None, status=None):
            events.append(("update", completed, status))
        def batch_print(self, renderable):
            events.append(("print", str(renderable)))
        def batch_finish(self, status="Done"):
            events.append(("finish", status))

    monkeypatch.setattr(core, "_reporter", TrackReporter())
    monkeypatch.setattr(backups, "make_backup", lambda s, label="world": events.append(("backup", s.name)))

    failed = cli.backup_each([s1, s2])
    assert failed == []
    assert events[0] == ("start", "Backing up servers", 2, "Backing up 'srv1'...")
    assert ("backup", "srv1") in events
    assert ("backup", "srv2") in events
    assert events[-1] == ("finish", "All backups complete.")


def test_rich_reporter_batch_progress_intercepts_start_dots():
    r = cli.RichReporter()
    r._batch = True
    r._progress = SimpleNamespace(
        console=SimpleNamespace(print=lambda *a, **k: None),
        update=lambda *a, **k: None,
        refresh=lambda: setattr(r, "_refreshed", True),
    )
    r._task_id = 1
    r.progress("Starting 'srv1'")
    r.progress(".")
    assert getattr(r, "_refreshed", False) is True
