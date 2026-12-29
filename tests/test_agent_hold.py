"""The agent: a development hold, autostart by boot time, a loop that cannot die, quieter and safer background work."""
import json
import os
import subprocess
import time

import pytest
from typer.testing import CliRunner

from mcctl import agent, alerts, cli, container, core, events, network, platform, remote, vpn, voice
from mcctl.core import Busy, Fail
from test_voice import running, through_vpn, voice_server  # noqa: F401  (the two fixtures are used by name below)


class Stop(BaseException):
    """Ends a run_forever loop in a test."""


@pytest.fixture
def lab(monkeypatch, tmp_path):
    """agent.run_forever with its state, log, signals and clock replaced, so a test can run it for a few passes."""
    monkeypatch.setattr(agent, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "agent.log")
    monkeypatch.setattr(agent.signal, "signal", lambda *a: None)
    monkeypatch.setattr(agent.signal, "alarm", lambda *a: 0, raising=False)      # Windows has none
    monkeypatch.setattr(agent, "next_delay", lambda: 0)
    monkeypatch.setattr(agent, "boot_time", lambda: 5000.0)

    class Lab:
        seen = []

        def run(self, stamps, passes, on_pass=None, boot_before=None, tick=None):
            if boot_before is not None:
                agent.save_state({"boot": boot_before})
            stamp_iter = iter(stamps)
            monkeypatch.setattr(agent, "code_stamp", lambda: next(stamp_iter))
            self.seen = []

            def fake_tick(state, first=False):
                if len(self.seen) >= passes:
                    raise Stop
                self.seen.append(first)
                if tick:
                    tick(len(self.seen))
                if on_pass:
                    on_pass(len(self.seen))
                return state
            monkeypatch.setattr(agent, "tick", fake_tick)
            try:
                agent.run_forever()
            except Stop:
                pass
            return self.seen

        @property
        def log(self):
            return agent.LOG_FILE.read_text() if agent.LOG_FILE.exists() else ""
    return Lab()


HELD = "code changed; restart held (mc agent reload when done)"


# ---------- the development hold ----------
def test_with_the_hold_on_a_code_change_is_told_once_and_the_agent_keeps_running(lab):
    agent.set_hold(True)
    lab.run(stamps=[1, 2, 3, 4], passes=3)                       # the code changes at every pass
    assert lab.seen == [False, False, False]
    assert lab.log.count(HELD) == 1 and "restarting the agent" not in lab.log


def test_without_the_hold_a_code_change_ends_the_agent_to_be_restarted_on_the_new_code(lab):
    with pytest.raises(SystemExit) as e:
        lab.run(stamps=[1, 2], passes=3)
    assert e.value.code == 0 and "mcctl code changed; restarting the agent" in lab.log
    assert json.loads(agent.STATE_FILE.read_text())["boot"] == 5000.0           # the state it leaves behind is complete


def test_turning_the_hold_off_applies_the_change_it_was_holding_back(lab):
    agent.set_hold(True)
    with pytest.raises(SystemExit):
        lab.run(stamps=[1, 2, 2, 2], passes=5, on_pass=lambda n: agent.set_hold(False) if n == 2 else None)
    assert lab.seen == [False, False] and lab.log.count(HELD) == 1 and "restarting the agent" in lab.log


def test_the_hold_is_a_machine_wide_setting_with_a_time(monkeypatch):
    assert agent.hold_since() is None and agent.hold_hours() is None
    agent.set_hold(True)
    assert agent.hold_since() == pytest.approx(time.time(), abs=5)
    assert agent.hold_hours(time.time() + 3 * 3600) == pytest.approx(3.0, abs=0.01)
    agent.set_hold(False)
    assert agent.hold_since() is None
    core.save_setting("agent_hold", "garbage")                    # a hand-edited settings file can't switch it on by accident
    assert agent.hold_since() is None
    core.save_setting("agent_hold", True)
    assert agent.hold_since() is None


def test_mc_agent_hold_and_reload_commands(monkeypatch):
    run = CliRunner().invoke
    assert run(cli.app, ["agent", "hold", "on"]).exit_code == 0 and agent.hold_since() is not None
    shown = run(cli.app, ["agent"]).output
    assert "Development hold is on" in shown and "mc agent reload" in shown
    assert run(cli.app, ["agent", "hold", "off"]).exit_code == 0 and agent.hold_since() is None
    assert run(cli.app, ["agent", "hold", "maybe"]).exit_code == 1
    assert "Development hold" not in run(cli.app, ["agent"]).output


@pytest.mark.parametrize("mac, expected", [
    (False, ["systemctl", "--user", "restart", "mc-agent.service"]),
    (True, ["launchctl", "kickstart", "-k", f"gui/501/{agent.LABEL}"]),
])
def test_reload_restarts_the_installed_agent_the_way_the_platform_does_it(monkeypatch, mac, expected):
    ran = []
    monkeypatch.setattr(agent.platform, "IS_MAC", mac)
    monkeypatch.setattr(agent.platform, "IS_WIN", False)
    monkeypatch.setattr(agent.os, "getuid", lambda: 501, raising=False)    # launchctl targets gui/<uid>; Windows has no getuid
    monkeypatch.setattr(agent, "agent_installed", lambda: True)
    monkeypatch.setattr(agent, "_launchd_label", lambda: agent.LABEL)
    monkeypatch.setattr(agent.subprocess, "run", lambda argv, **kw: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    agent.reload()
    assert ran == [expected]


def test_reload_says_why_it_failed_and_needs_an_installed_agent(monkeypatch):
    monkeypatch.setattr(agent, "agent_installed", lambda: False)
    with pytest.raises(Fail, match="isn't installed"):
        agent.reload()
    monkeypatch.setattr(agent, "agent_installed", lambda: True)
    monkeypatch.setattr(agent.platform, "IS_MAC", False)
    monkeypatch.setattr(agent.platform, "IS_WIN", False)
    monkeypatch.setattr(agent.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 5, "", "Unit not found"))
    with pytest.raises(Fail, match="Unit not found"):
        agent.reload()


def test_doctor_warns_when_the_hold_has_been_on_for_over_twelve_hours(monkeypatch):
    def agent_checks():
        return [c for c in network.doctor([]) if c.group == "Agent"]
    assert agent_checks() == []
    core.save_setting("agent_hold", time.time() - 2 * 3600)
    assert all(c.good for c in agent_checks())
    core.save_setting("agent_hold", time.time() - 13 * 3600)
    bad = [c for c in agent_checks() if not c.good]
    assert bad and "13 h" in bad[0].message and "mc agent reload" in bad[0].fix


# ---------- autostart is for a boot, not for any restart ----------
def test_only_a_new_boot_counts_as_a_start_of_the_day(lab):
    lab.run(stamps=[1, 1, 1], passes=2, boot_before=3000.0)                  # the machine was restarted since the agent last ran
    assert lab.seen == [True, False]
    lab.run(stamps=[1, 1, 1], passes=2)                                      # install, kickstart, crash, new code: same boot
    assert lab.seen == [False, False]
    assert json.loads(agent.STATE_FILE.read_text())["boot"] == 5000.0


def test_a_state_file_without_a_boot_time_is_not_a_boot(lab):
    assert not agent.fresh_boot({}, 5000.0) and not agent.fresh_boot({"boot": 5000.0}, None)
    assert not agent.fresh_boot({"boot": 4970.0}, 5000.0)                    # the clock may wobble by a few seconds
    assert agent.fresh_boot({"boot": 4000.0}, 5000.0)
    lab.run(stamps=[1, 1], passes=1)                                         # first run ever, or a state from an older mc
    assert lab.seen == [False]


def test_a_failed_first_pass_leaves_autostart_for_the_next_one(lab):
    def boom(n):
        if n == 1:
            raise RuntimeError("boom")
    lab.run(stamps=[1] * 5, passes=3, boot_before=3000.0, tick=boom)
    assert lab.seen == [True, True, False]
    assert "pass failed: RuntimeError: boom" in lab.log


# ---------- the loop cannot die ----------
def test_a_pass_that_raises_is_logged_and_the_agent_goes_on(lab):
    def boom(n):
        raise OSError("disk on fire") if n == 2 else ValueError("odd") if n == 1 else None
    lab.run(stamps=[1] * 6, passes=4, tick=boom)
    assert len(lab.seen) == 4                                                # it kept going through two failed passes
    assert "pass failed: ValueError: odd" in lab.log and "pass failed: OSError: disk on fire" in lab.log


def test_the_watchdog_ends_a_stuck_pass_but_per_server_handlers_cannot_swallow_it(lab, make_server, monkeypatch):
    assert not issubclass(agent.PassTimeout, Exception)
    with pytest.raises(agent.PassTimeout):
        agent._on_alarm(14, None)
    make_server()
    monkeypatch.setattr(agent, "reconcile", lambda *a: (_ for _ in ()).throw(agent.PassTimeout("stuck")))
    with pytest.raises(agent.PassTimeout):                                   # tick's `except Exception` for one server lets it through
        agent.tick({})
    lab.run(stamps=[1] * 4, passes=2, tick=lambda n: (_ for _ in ()).throw(agent.PassTimeout("a pass took too long")) if n == 1 else None)
    assert "pass failed: PassTimeout: a pass took too long" in lab.log and len(lab.seen) == 2


def test_a_term_signal_becomes_a_clean_exit_so_finally_blocks_run():
    with pytest.raises(SystemExit) as e:
        agent._on_term(15, None)
    assert e.value.code == 0
    cleaned = []
    with pytest.raises(SystemExit):
        try:
            agent._on_term(15, None)
        finally:
            cleaned.append("save-on")
    assert cleaned == ["save-on"]


def test_the_agent_log_never_raises_and_rotates(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "logs" / "agent.log")
    monkeypatch.setattr(agent, "LOG_MAX", 300)
    for n in range(40):
        agent.log(f"line {n} " + "x" * 20)
    assert sorted(p.name for p in (tmp_path / "logs").iterdir()) == ["agent.log", "agent.log.1", "agent.log.2", "agent.log.3"]
    (tmp_path / "blocked").write_text("a file where a folder should be")
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "blocked" / "agent.log")
    agent.log("nowhere to write this")                                       # no exception


@pytest.mark.skipif(os.name == "nt", reason="symlinks and utime(follow_symlinks=False) are POSIX-only")
def test_code_stamp_skips_editor_leftovers_and_vanished_files(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("x")
    os.utime(tmp_path / "a.py", (1000, 1000))
    (tmp_path / ".#a.py").symlink_to("nowhere:123")                          # an editor's lock file: a link to nothing
    (tmp_path / "b.py").symlink_to(tmp_path / "gone.py")                     # a link whose target was just removed
    (tmp_path / ".hidden.py").write_text("y")
    os.utime(tmp_path / ".hidden.py", (9999, 9999), follow_symlinks=False)
    monkeypatch.setattr(agent, "__file__", str(tmp_path / "agent.py"))
    assert agent.code_stamp() == 1000


def test_the_heartbeat_allows_for_the_idle_pace(monkeypatch):
    assert agent.STALE_AFTER == agent.IDLE_TICK + 2 * agent.TICK == 180
    monkeypatch.setattr(agent, "agent_installed", lambda: True)
    monkeypatch.setattr(agent, "heartbeat_age", lambda: 150.0)               # a normal gap when nothing is running
    assert "Agent running" in CliRunner().invoke(cli.app, ["agent"]).output
    monkeypatch.setattr(agent, "heartbeat_age", lambda: 200.0)
    assert "not checking in" in CliRunner().invoke(cli.app, ["agent"]).output


# ---------- systemd ----------
def test_the_systemd_unit_leaves_servers_running_when_the_agent_restarts(monkeypatch, tmp_path):
    assert "KillMode=process" in agent.unit_text()
    unit = tmp_path / "systemd" / "mc-agent.service"
    monkeypatch.setattr(agent, "UNIT", unit)
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "logs" / "agent.log")
    monkeypatch.setattr(agent.shutil, "which", lambda name: "/bin/systemctl")
    monkeypatch.setattr(agent, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    agent.install_systemd()
    assert "KillMode=process" in unit.read_text() and not list(unit.parent.glob(".*.tmp"))


def test_doctor_notices_an_old_unit_that_kills_servers_with_the_agent(monkeypatch, tmp_path):
    unit = tmp_path / "mc-agent.service"
    unit.write_text("[Service]\nRestart=always\n")
    monkeypatch.setattr(agent, "UNIT", unit)
    monkeypatch.setattr(platform, "IS_MAC", False)
    monkeypatch.setattr(platform, "IS_WIN", False)
    bad = [c for c in network.doctor([]) if c.group == "Agent" and not c.good]
    assert bad and "older mc" in bad[0].message and bad[0].fix == "mc agent install"
    unit.write_text(agent.unit_text())
    assert [c for c in network.doctor([]) if c.group == "Agent" and not c.good] == []


# ---------- joins are read from the server's own lines, whole, from the right file ----------
def feed_log(s, text, mode="a"):
    s.log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(s.log_path, mode) as f:
        f.write(text)


def seen_events(s):
    return [(e["kind"], e["text"]) for e in events.recent(50, server=s.name)]


def test_chat_cannot_fake_a_join_or_a_leave(make_server):
    s = make_server()
    feed_log(s, "[12:00:00] [Server thread/INFO]: Old joined the game\n", "w")
    st = {}
    agent.watch_joins(s, st)                                                  # history is skipped on the first look
    feed_log(s, "[12:00:01] [Server thread/INFO]: Steve joined the game\n"
                "[12:00:02] [Server thread/INFO]: <Mallory> : Bob joined the game\n"
                "[12:00:03] [Server thread/INFO]: [Server] Eve left the game\n"
                "[12:00:04] [Server thread/INFO]: <Mallory> hi: Carol left the game\n"
                "[12:00:05] [Server thread/INFO]: Steve left the game\n"
                "[12:00:06 INFO]: Kim joined the game\n")                    # Paper's layout
    agent.watch_joins(s, st)
    assert seen_events(s) == [("join", "Steve joined"), ("leave", "Steve left"), ("join", "Kim joined")]


def test_a_half_written_line_waits_for_the_rest(make_server):
    s = make_server()
    feed_log(s, "", "w")
    st = {}
    agent.watch_joins(s, st)
    feed_log(s, "[12:00:01] [Server thread/INFO]: Alex joi")
    agent.watch_joins(s, st)
    assert seen_events(s) == []
    feed_log(s, "ned the game\n")
    agent.watch_joins(s, st)
    assert seen_events(s) == [("join", "Alex joined")]
    agent.watch_joins(s, st)
    assert len(seen_events(s)) == 1                                           # nothing is counted twice


def test_a_new_log_file_is_read_from_its_start_even_when_it_is_bigger_than_the_old_position(make_server):
    s = make_server()
    feed_log(s, "[11:00:00] [Server thread/INFO]: Old joined the game\n", "w")
    st = {}
    agent.watch_joins(s, st)
    new = s.log_path.with_name("fresh.log")
    new.write_text("[12:00:00] [Server thread/INFO]: Zed joined the game\n" + "[12:00:01] [Server thread/INFO]: filler line\n" * 30)
    os.replace(new, s.log_path)                                               # Minecraft starts a fresh latest.log on every start
    agent.watch_joins(s, st)
    assert seen_events(s) == [("join", "Zed joined")]
    s.log_path.write_text("[13:00:00] [Server thread/INFO]: Yan joined the game\n")      # smaller again: also from the start
    agent.watch_joins(s, st)
    assert seen_events(s)[-1] == ("join", "Yan joined")


def test_a_missing_log_is_not_an_error(make_server):
    agent.watch_joins(make_server(), {})


# ---------- the scheduled backup ----------
@pytest.fixture
def backup_lab(make_server, monkeypatch):
    s = make_server(schedules={"backup_every": 3600})
    monkeypatch.setattr(core.Server, "state", lambda self, *a, **k: "running")
    monkeypatch.setattr(agent, "watch_joins", lambda s, st: None)
    monkeypatch.setattr(agent.idle, "check", lambda s, st, now: None)
    told, calls = [], []
    monkeypatch.setattr(agent.alerts, "deliver", lambda level, server, text, log, record=True: told.append(text))
    monkeypatch.setattr(agent.backups, "status", lambda made: "verified")
    pruned = []
    monkeypatch.setattr(agent.backups, "prune", lambda *a, **k: pruned.append(1))

    class Lab:
        pass
    lab = Lab()
    lab.s, lab.told, lab.calls, lab.pruned, lab.outcome = s, told, calls, pruned, [Fail("Not enough free disk space")]

    def make(label="world"):
        calls.append(1)
        out = lab.outcome[0] if len(lab.outcome) == 1 else lab.outcome.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out
    monkeypatch.setattr(agent.backups, "make_backup", make)
    return lab


def test_a_failing_scheduled_backup_is_told_once_and_retried_later_not_every_pass(backup_lab):
    s, st, t0 = backup_lab.s, {}, 1_000_000.0
    agent.reconcile(s, st, False, t0)
    assert len(backup_lab.calls) == 1 and st["backup_retry_at"] == t0 + agent.BACKUP_RETRY and "last_backup" not in st
    assert len(backup_lab.told) == 1 and "Not enough free disk space" in backup_lab.told[0] and "30 minutes" in backup_lab.told[0]
    for pass_no in range(1, 5):                                               # the next passes, 30 s apart
        agent.reconcile(s, st, False, t0 + 30 * pass_no)
    assert len(backup_lab.calls) == 1
    agent.reconcile(s, st, False, t0 + agent.BACKUP_RETRY + 1)                # time for another try: it fails again, silently
    assert len(backup_lab.calls) == 2 and len(backup_lab.told) == 1


def test_a_backup_that_works_again_clears_the_failure_and_waits_for_its_schedule(backup_lab, tmp_path):
    s, st, t0 = backup_lab.s, {}, 1_000_000.0
    agent.reconcile(s, st, False, t0)
    backup_lab.outcome[:] = [tmp_path / "world.zip"]
    agent.reconcile(s, st, False, t0 + agent.BACKUP_RETRY + 1)
    assert st["last_backup"] == t0 + agent.BACKUP_RETRY + 1 and "backup_retry_at" not in st and "backup_failed" not in st
    assert backup_lab.pruned == [1]
    n = len(backup_lab.calls)
    agent.reconcile(s, st, False, t0 + agent.BACKUP_RETRY + 600)
    assert len(backup_lab.calls) == n                                         # not due again for an hour


def test_the_backup_is_recorded_even_when_pruning_or_the_offsite_copy_fails(backup_lab, monkeypatch, tmp_path):
    s, st = backup_lab.s, {}
    backup_lab.outcome[:] = [tmp_path / "world.zip"]
    monkeypatch.setattr(agent.backups, "prune", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("prune broke")))
    agent.scheduled_backup(s, st, 5_000_000.0)
    assert st["last_backup"] == 5_000_000.0
    s.update(backup_push_to="vps")
    monkeypatch.setattr(agent.backups, "push", lambda s_: (_ for _ in ()).throw(Fail("no route")))
    st.clear()
    agent.scheduled_backup(s, st, 5_100_000.0)
    assert st["last_backup"] == 5_100_000.0 and any("no route" in t for t in backup_lab.told)


def test_a_server_that_is_busy_for_a_moment_is_asked_again_soon_without_an_alert(backup_lab):
    backup_lab.outcome[:] = [Busy("Another operation is already running")]
    st = {}
    agent.scheduled_backup(backup_lab.s, st, 1_000_000.0)
    assert st["backup_retry_at"] == 1_000_120.0 and backup_lab.told == [] and "backup_failed" not in st


# ---------- the VPN repair ----------
def test_heal_leaves_a_container_docker_is_already_restarting_alone(monkeypatch):
    vpn.setup("A" * 43 + "=")
    core.save_setting("vpn_desired", True)
    started = []
    monkeypatch.setattr(vpn, "start", lambda **kw: started.append(kw))
    monkeypatch.setattr(container, "available", lambda: True)
    for status in ("restarting", "created"):
        monkeypatch.setattr(container, "inspect", lambda name, fresh=False, s=status: {"State": {"Status": s, "StartedAt": "2026-10-02T15:00:00Z"}})
        assert vpn.heal() is None
    assert started == []


def test_heal_recreates_a_dead_vpn_without_pulling_and_not_again_within_the_cooldown(monkeypatch):
    vpn.setup("A" * 43 + "=")
    core.save_setting("vpn_desired", True)
    monkeypatch.setattr(vpn, "_stuck", {"since": None, "restarted": float("-inf")})
    started = []
    monkeypatch.setattr(vpn, "start", lambda **kw: started.append(kw))
    monkeypatch.setattr(container, "available", lambda: True)
    monkeypatch.setattr(container, "inspect", lambda name, fresh=False: {"State": {"Status": "exited", "StartedAt": "x"}})
    assert vpn.heal(now=10.0) == "restarted the VPN stack"
    assert started == [{"wait": False, "refresh": False}]                     # no waiting, and never a pull
    assert vpn.heal(now=100.0) is None and len(started) == 1                  # every recreation changes the address
    assert vpn.heal(now=10.0 + vpn.RESTART_COOLDOWN + 1) == "restarted the VPN stack" and len(started) == 2


def test_the_cooldown_does_not_block_a_repair_just_after_the_machine_booted():
    assert vpn._stuck["restarted"] == float("-inf")                           # monotonic() is small right after boot: 0.0 would read as "just now"


# ---------- nothing waits for ever ----------
def test_a_docker_command_that_hangs_is_stopped_and_reported_not_raised(monkeypatch):
    seen = {}

    def hang(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(container, "docker_path", lambda: "/usr/bin/docker")
    monkeypatch.setattr(container.subprocess, "run", hang)
    r = container.docker("ps")
    assert seen["timeout"] == 60 and r.returncode == 124 and "timed out after 60 s" in r.stderr
    container.docker("pull", "x", timeout=5)
    assert seen["timeout"] == 5


def test_pull_and_run_may_take_longer_than_an_ordinary_docker_command(monkeypatch):
    timeouts = {}

    def fake(*args, timeout=60, **kw):
        timeouts[args[0]] = timeout
        return subprocess.CompletedProcess(args, 1 if args[0] == "image" else 0, "", "")      # the image is not here yet
    monkeypatch.setattr(container, "docker", fake)
    container.pull("some/image")
    container.run("--name", "x", "some/image")
    container.host_gateway_ip()
    assert timeouts["pull"] >= 600 and timeouts["run"] >= 300             # a first pull is legitimately slow


def test_ssh_notices_a_dead_connection_and_rsync_gives_up_when_idle(monkeypatch):
    assert "ServerAliveInterval=15" in remote.SSH_OPTS and "ServerAliveCountMax=4" in remote.SSH_OPTS
    core.save_setting("remotes", {"vps": {"host": "h", "user": "u", "path": "~/mc", "port": 22}})
    ran = []
    monkeypatch.setattr(remote.shutil, "which", lambda name: "/usr/bin/rsync")
    monkeypatch.setattr(remote.subprocess, "call", lambda argv, **kw: ran.append((argv, kw)) or 0)
    remote.setup("vps")
    mkdir, rsync = ran[0], ran[1]
    assert mkdir[1].get("timeout") and "--timeout=120" in rsync[0]


def test_an_unreachable_remote_is_a_sentence_not_a_traceback(monkeypatch):
    core.save_setting("remotes", {"vps": {"host": "h", "user": "u", "path": "~/mc", "port": 22}})
    monkeypatch.setattr(remote.shutil, "which", lambda name: "/usr/bin/rsync")

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(remote.subprocess, "call", hang)
    with pytest.raises(Fail, match="Could not reach u@h over SSH"):
        remote.setup("vps")


# ---------- one server's trouble stays its own ----------
def test_a_server_with_an_unreadable_config_does_not_silence_the_alerts_of_the_others(make_server):
    bad = make_server("pytest-bad")
    good = make_server("pytest-good", port=25570)
    (bad.dir / "instance.json").write_text("{ this is not json")
    row = {"servers": {"pytest-bad": {"mspt": 400.0, "ram": 1.0}, "pytest-good": {"mspt": 400.0, "ram": 1.0}}}
    state = {}
    alerts.check(state, row, [bad, good], 1000.0, disk_free_gb=100)
    out = alerts.check(state, row, [bad, good], 1100.0, disk_free_gb=100)
    assert [(lvl, name) for lvl, name, _ in out] == [("alert", "pytest-good")] and "lagging" in out[0][2]


def test_one_servers_voice_trouble_does_not_stop_the_others_in_a_pass(make_server, monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "agent.log")
    for name, port in (("pytest-a", 25565), ("pytest-b", 25570)):
        make_server(name, port=port)
    monkeypatch.setattr(agent, "reconcile", lambda *a: None)
    monkeypatch.setattr(agent, "record_metrics", lambda state, now: None)
    monkeypatch.setattr(agent.vpn, "heal", lambda: None)
    monkeypatch.setattr(agent.share, "bonjour_ensure", lambda: None)
    maintained = []

    def maintain(s, log):
        maintained.append(s.name)
        if s.name == "pytest-a":
            raise RuntimeError("config unreadable")
    monkeypatch.setattr(agent.voice, "maintain", maintain)
    agent.tick({})
    assert maintained == ["pytest-a", "pytest-b"] and "voice pytest-a: unexpected RuntimeError" in agent.LOG_FILE.read_text()


# ---------- Simple Voice Chat ----------
def test_the_voice_port_is_not_moved_again_while_the_restart_for_the_last_move_is_waiting(
        make_server, through_vpn, running, monkeypatch):  # noqa: F811
    s = voice_server(make_server)
    through_vpn(s.name, mac_vpn=False)
    monkeypatch.setattr(voice, "udp_free", lambda port, bind="": port != 24454)
    (s.dir / "logs").mkdir(exist_ok=True)
    (s.dir / "logs" / "latest.log").write_text("[ERROR] (voicechat) Voice chat server could not start: Address already in use\n")
    moves = []
    real = voice.ensure_port
    monkeypatch.setattr(voice, "ensure_port", lambda srv: moves.append(1) or real(srv))
    now = 1_000_000.0
    first = voice.maintain(s, log=lambda m: None, now=now, settle=3600)
    assert "now 24455" in first and len(moves) == 1 and voice.pending_restart(s)
    (s.dir / "logs" / "latest.log").write_text("[ERROR] (voicechat) Voice chat server could not start: Address already in use\n")   # still the old line
    for step in (30, 60, 90):
        voice.maintain(s, log=lambda m: None, now=now + step, settle=3600)
    assert len(moves) == 1 and voice.udp_port(s) == 24455                      # it settled on the new port instead of flipping
    done = voice.maintain(s, log=lambda m: None, now=now + 4000, settle=3600)
    assert running["scheduled"] == [(s.name, "restart", "15s")] and "restarting" in done
