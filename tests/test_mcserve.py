"""Sharing MC_HOME with mcserve (contract v1): the run marker, ownership refusals, the agent leaving mcserve's worlds alone,
the start guard on busy ports, and copies that never carry mcserve's identity."""
import json
import os
import subprocess
import time
import zipfile

import pytest
from typer.testing import CliRunner

from mcctl import agent, backups, cli, config, core, countdown, files, servers, settings_schema
from mcctl import container as dk
from mcctl.core import Fail
from mcctl.rcon import RconTimeout

DEAD_PID = 999999             # above the highest pid macOS and Linux hand out by default: never alive


STARTED = time.time()       # as mcserve writes it: just after the process it names was started


def marker(s, runtime="native", pid=None, container=None, started=STARTED):
    data = {"schema": 1, "runtime": runtime, "pid": pid, "container": container, "runtime_pid": os.getpid(), "started": started}
    (s.dir / core.MCSERVE_MARKER).write_text(json.dumps(data), encoding="utf-8")
    return data


@pytest.fixture
def live(make_server):
    """A world mcserve runs natively right now (the marker names this test's own, living, process)."""
    s = make_server()
    marker(s, pid=os.getpid())
    return s


@pytest.fixture
def docker_up(monkeypatch):
    up = {"mcserve-pytest-a": "running"}
    monkeypatch.setattr(dk, "state", lambda name: up.get(name, "missing"))
    monkeypatch.setattr(dk, "health", lambda name: "none" if name in up else "missing")
    return up


# ----- live or stale -----
def test_a_native_marker_is_live_only_while_its_process_lives(make_server):
    s = make_server()
    assert s.mcserve_run() is None and s.owner() is None
    marker(s, pid=os.getpid())
    assert s.mcserve_run()["runtime"] == "native" and s.owner() == "mcserve" and s.up()
    assert s.java_pid() == os.getpid() and s.started_at() == STARTED
    marker(s, pid=DEAD_PID)
    assert s.mcserve_run() is None and s.owner() is None and not s.up() and s.state() == "stopped"
    assert (s.dir / core.MCSERVE_MARKER).exists()                   # a stale marker is ignored, never deleted


def test_a_marker_older_than_the_process_it_names_is_stale(make_server):
    s = make_server()
    marker(s, pid=os.getpid(), started=1000.0)                      # left from before a reboot; the number is somebody else's now
    assert s.mcserve_run() is None and s.owner() is None


@pytest.mark.parametrize("text", ["", "not json", "[1, 2]", '{"runtime": "native", "pid": null}', '{"runtime": "native", "pid": true}',
                                  '{"runtime": "docker", "container": null}'])
def test_a_broken_or_empty_marker_is_never_live(make_server, text):
    s = make_server()
    (s.dir / core.MCSERVE_MARKER).write_text(text, encoding="utf-8")
    assert s.mcserve_run() is None and s.owner() is None


def test_a_docker_marker_is_live_while_its_container_runs(make_server, docker_up, monkeypatch):
    s = make_server()
    marker(s, runtime="docker", container="mcserve-pytest-a")
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: True)
    assert s.owner() == "mcserve" and s.state() == "running" and s.java_pid() is None
    docker_up["mcserve-pytest-a"] = "restarting"
    assert s.owner() == "mcserve"
    docker_up["mcserve-pytest-a"] = "exited"
    assert s.owner() is None and s.state() == "stopped"


def test_a_docker_marker_with_docker_down_is_stale_and_does_not_block(make_server):
    s = make_server()                                               # conftest: no docker CLI at all, like Docker Desktop quit
    marker(s, runtime="docker", container="mcserve-pytest-a")
    assert s.mcserve_run() is None and s.state() == "stopped"


def test_state_is_running_or_starting_by_the_game_port(live, monkeypatch):
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: False)
    assert live.state() == "starting"
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: port == live.port)
    assert live.state() == "running"


# ----- refusals -----
REFUSED = "'pytest-a' is running under mcserve; stop it from the mcserve portal."


@pytest.mark.parametrize("action", [
    lambda s: servers.start(s, force_mods=True),
    lambda s: servers.stop(s),
    lambda s: servers.restart(s),
    lambda s: servers.kill(s),
    lambda s: servers.delete(s.name),
    lambda s: servers.rename(s.name, "pytest-new"),
    lambda s: servers.clone(s.name, "pytest-copy", port=25577, with_world=True),
    lambda s: backups.world_import(s, s.dir),
    lambda s: s.require_stopped("restore a backup"),
    lambda s: countdown.schedule(s, "restart", 60, spawn=False),
])
def test_mc_refuses_to_run_or_change_a_world_mcserve_runs(live, monkeypatch, action):
    monkeypatch.setattr(servers, "port_open", lambda *a, **k: False)
    config.save(live.cfg_path, live.inst)                           # (a first load upgrades an old instance.json: not the point here)
    before = (live.dir / "instance.json").read_text()
    with pytest.raises(Fail) as e:
        action(live)
    assert str(e.value) == REFUSED
    assert live.dir.exists() and (live.dir / "instance.json").read_text() == before     # nothing moved, nothing rewritten


def test_read_only_things_still_work(live, monkeypatch):
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: True)
    (live.dir / "logs").mkdir()
    (live.dir / "logs" / "latest.log").write_text("[Server thread/INFO]: Done\n", encoding="utf-8")
    live.require_up()                                               # logs / players / RCON commands are allowed
    assert live.log_size() > 0


def test_a_stale_marker_never_blocks_mc(make_server, monkeypatch):
    s = make_server()
    marker(s, pid=DEAD_PID)
    s.require_stopped("restore a backup")
    servers.rename(s.name, "pytest-new")
    assert core.Server("pytest-new").dir.exists()


def test_bulk_commands_skip_mcserve_worlds_with_a_note(live, make_server, monkeypatch, capsys):
    other = make_server("pytest-b", port=25566)
    stopped = []
    monkeypatch.setattr(servers, "stop", lambda s, **kw: stopped.append(s.name))
    monkeypatch.setattr(servers, "restart", lambda s: stopped.append("re:" + s.name))
    assert cli.stop_each([live, other]) == [] and cli.restart_each([live, other]) == []
    assert stopped == ["pytest-b", "re:pytest-b"]
    assert "Skipped 'pytest-a': it is running under mcserve" in capsys.readouterr().out
    assert cli.stop_each([live]) == []                              # asked for by name: servers.stop gives the refusal (mocked here)
    assert stopped[-1] == "pytest-a"


def test_status_and_list_say_managed_by_mcserve(live, monkeypatch):
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: False)
    r = CliRunner().invoke(cli.app, ["-s", "pytest-a", "status"])
    assert r.exit_code == 0, r.output
    assert "starting" in r.output and "managed by mcserve" in r.output
    r = CliRunner().invoke(cli.app, ["servers"])
    assert r.exit_code == 0 and "managed by mcserve" in r.output


def test_the_dashboard_and_menu_bar_stats_carry_the_owner(live, monkeypatch):
    from mcctl import resources
    monkeypatch.setattr(core, "port_open", lambda host, port, timeout=1.5: False)
    st = resources.Sampler().server(live, with_game=False, world=False)
    assert st.state == "starting" and st.managed_by == "mcserve"


# ----- the agent -----
def test_the_agent_leaves_an_mcserve_world_alone_and_says_so_once(live, make_server, monkeypatch):
    other = make_server("pytest-b", port=25566)
    live.update(desired="running", keep_alive=True)
    lines, seen, voiced, swept = [], [], [], []
    monkeypatch.setattr(agent, "log", lines.append)
    monkeypatch.setattr(agent, "reconcile", lambda s, st, first, now: seen.append(s.name))
    monkeypatch.setattr(agent, "record_metrics", lambda state, now: None)
    monkeypatch.setattr(agent.vpn, "heal", lambda: None)
    monkeypatch.setattr(agent.share, "bonjour_ensure", lambda: None)
    monkeypatch.setattr(agent.voice, "maintain", lambda s, log: voiced.append(s.name))
    monkeypatch.setattr(agent.moderation, "sweep", lambda s: swept.append(s.name) or [])
    from mcctl import menubar
    monkeypatch.setattr(menubar, "supervise", lambda: None)
    state = {}
    for _ in range(3):
        agent.tick(state)
    assert seen == voiced == swept == [other.name] * 3
    assert sum("running under mcserve" in ln for ln in lines) == 1      # one line when skipping starts, not one per pass
    assert live.inst.desired == "stopped"                               # mc gave the world up: no "crash restart" after mcserve stops it
    marker(live, pid=DEAD_PID)                                          # mcserve stopped it
    agent.tick(state)
    assert sorted(seen[-2:]) == ["pytest-a", "pytest-b"]                # back under the agent's care
    assert sum("no longer running under mcserve" in ln for ln in lines) == 1


def test_voice_upkeep_never_touches_an_mcserve_world(live, monkeypatch):
    from mcctl import voice
    monkeypatch.setattr(voice, "sync", lambda s, now: (_ for _ in ()).throw(AssertionError("wrote the voice config")))
    assert voice.maintain(live, log=lambda m: None) == ""


# ----- the start guard -----
def test_start_refuses_when_the_game_port_is_taken_by_another_program(make_server, monkeypatch):
    s = make_server()
    monkeypatch.setattr(servers, "port_open", lambda host, port, timeout=1.5: port == s.port)
    with pytest.raises(Fail, match=r"^port 25565 is in use by another program \(mcserve\?\)$"):
        servers.start(s, force_mods=True)


def test_start_refuses_when_the_rcon_port_is_taken_before_touching_settings(make_server, monkeypatch):
    s = make_server(props={"enable-rcon": "true", "rcon.port": "25600", "rcon.password": "short"})
    before = (s.dir / "server.properties").read_text()
    monkeypatch.setattr(servers, "port_open", lambda host, port, timeout=1.5: port == 25600)
    with pytest.raises(Fail, match=r"^port 25600 is in use by another program \(mcserve\?\)$"):
        servers.start(s, force_mods=True)
    assert (s.dir / "server.properties").read_text() == before


# ----- copies, backups, the shared files -----
def test_a_clone_drops_the_marker_and_mcservess_key_but_keeps_other_keys(make_server, monkeypatch):
    s = make_server(mcserve={"id": "w-123"}, someone_else={"keep": True})
    marker(s, pid=DEAD_PID)
    monkeypatch.setattr(servers, "port_open", lambda *a, **k: False)
    for name, with_world in (("pytest-copy", False), ("pytest-dup", True)):
        servers.clone(s.name, name, port=25577 if with_world is False else 25578, with_world=with_world)
        copy = core.Server(name)
        raw = json.loads(copy.cfg_path.read_text())
        assert not (copy.dir / core.MCSERVE_MARKER).exists()
        assert core.MCSERVE_KEY not in raw and raw["someone_else"] == {"keep": True}
    assert json.loads(s.cfg_path.read_text())["mcserve"] == {"id": "w-123"}       # the original keeps its identity


def test_unknown_instance_keys_and_other_property_lines_survive_edits(make_server):
    s = make_server(mcserve={"id": "w-1", "routes": ["a"]}, future_thing=7)
    with open(s.dir / "server.properties", "a", encoding="utf-8") as f:
        f.write("# a comment mcserve wrote\nrcon.port=25600\n")
    s.update(ram_gb=5)
    s.set_prop("motd", "hello")
    raw = json.loads(s.cfg_path.read_text())
    assert raw["mcserve"] == {"id": "w-1", "routes": ["a"]} and raw["future_thing"] == 7 and raw["ram_gb"] == 5
    assert config.load(s.cfg_path).extra["mcserve"]["id"] == "w-1"
    text = (s.dir / "server.properties").read_text()
    assert "# a comment mcserve wrote\n" in text and "rcon.port=25600\n" in text and "motd=hello\n" in text


def test_backups_leave_the_marker_out_and_the_file_browser_hides_it(make_server):
    s = make_server()
    (s.dir / "world").mkdir()
    (s.dir / "world" / "level.dat").write_bytes(b"x")
    (s.dir / "world" / core.MCSERVE_MARKER).write_text("{}")         # even one that ended up inside the world folder
    marker(s, pid=DEAD_PID)
    backups.make_backup(s)
    zpath = next(s.backups_dir.glob("*.zip"))
    with zipfile.ZipFile(zpath) as z:
        assert not any(n.endswith(core.MCSERVE_MARKER) for n in z.namelist()) and "world/level.dat" in z.namelist()
    assert core.MCSERVE_MARKER in files.HIDDEN_NAMES


def test_mcserve_files_at_the_root_are_not_servers(make_server):
    make_server()
    for d in ("consent", "archives"):
        (core.ROOT / d).mkdir(exist_ok=True)
    (core.ROOT / "routes.json").write_text("{}")
    try:
        assert [s.name for s in core.all_servers()] == ["pytest-a"]
    finally:
        for d in ("consent", "archives"):
            (core.ROOT / d).rmdir()
        (core.ROOT / "routes.json").unlink()


def test_vpn_stop_all_skips_an_mcserve_world_with_a_note(live, monkeypatch):
    from mcctl import vpn
    stopped, said = [], []
    monkeypatch.setattr(servers, "stop", lambda s: stopped.append(s.name))
    monkeypatch.setattr(vpn, "info", said.append)
    monkeypatch.setattr(vpn, "ok", said.append)
    monkeypatch.setattr(vpn, "warn", said.append)
    monkeypatch.setattr(vpn.dk, "available", lambda: False)
    vpn.stop(stop_all=True)
    assert stopped == [] and any("Skipped 'pytest-a': it is running under mcserve" in m for m in said)


# ----- the console of a world mcserve runs: RCON or nothing -----
@pytest.fixture
def typed(monkeypatch):
    """Every tmux command mc tries to run (other than listing sessions to check what is up)."""
    calls = []

    def fake(*a, **k):
        if a and a[0] == "list-sessions":
            return subprocess.CompletedProcess(["tmux", *a], 1, "", "")
        calls.append(a)
        return subprocess.CompletedProcess(["tmux", *a], 0, "", "")

    monkeypatch.setattr(core, "tmux", fake)
    return calls


def test_a_silent_rcon_answers_no_question_and_refuses_every_command(live, typed):
    assert live.run("list", wait=0) == "" and live.run("tick query", wait=0) == ""
    for command in ("save-off", "save-on", "ban someone", "say hi"):
        with pytest.raises(Fail, match="mcserve portal"):
            live.run(command, wait=0)
    with pytest.raises(Fail, match="mcserve portal"):
        live.send("stop")
    assert typed == []                                              # nothing typed at a session that isn't mc's to type into


def test_no_backup_is_made_while_saving_cannot_be_paused(live, typed, monkeypatch):
    monkeypatch.setattr(core, "port_open", lambda *a, **k: True)
    (live.dir / "world").mkdir()
    (live.dir / "world" / "level.dat").write_bytes(b"x")
    with pytest.raises(Fail, match="world saving can't be paused"):
        backups.make_backup(live)
    assert not list(live.backups_dir.glob("*.zip*")) and typed == []


def test_a_backup_pauses_saving_over_rcon_when_it_answers(live, monkeypatch):
    sent = []
    monkeypatch.setattr(core, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(core.Server, "run", lambda self, command, **k: sent.append(command) or "There are 0 of a max of 20 players online:")
    (live.dir / "world").mkdir()
    (live.dir / "world" / "level.dat").write_bytes(b"x")
    assert backups.make_backup(live).exists()
    assert sent == ["list", "save-off", "save-all flush", "save-on"]


def test_the_console_and_a_live_mod_fix_are_refused_before_anything_happens(live, monkeypatch):
    from mcctl import moddoctor
    sent = []
    monkeypatch.setattr(core.Server, "run", lambda self, command, **k: sent.append(command) or "")
    result = CliRunner().invoke(cli.app, ["-s", live.name, "console"])
    assert result.exit_code == 1 and "console is in the mcserve portal" in str(result.exception)
    with pytest.raises(Fail) as e:
        moddoctor.fix_now(live, sleep=lambda seconds: None)
    assert str(e.value) == REFUSED and sent == []                   # no "restarting in 30 seconds" to players mc can't restart


def test_an_rcon_port_that_mc_is_about_to_change_never_blocks_a_start(make_server, monkeypatch):
    make_server(props={"rcon.port": "25575"})                                    # running: it holds 25575
    s = make_server("pytest-b", port=25566, props={"rcon.port": "25575"})        # still on Minecraft's default
    monkeypatch.setattr(servers, "port_open", lambda host, port, timeout=1.5: port == 25575)

    class Reached(Exception):
        pass

    def reached(self, used_ports=()):
        raise Reached(self.rcon_port_for(used_ports))
    monkeypatch.setattr(core.Server, "ensure_rcon", reached)
    with pytest.raises(Reached) as e:
        servers.start(s, force_mods=True)
    assert e.value.args == (25576,)


def test_a_silent_docker_leaves_an_mcserve_docker_world_unknown_not_stopped(make_server, monkeypatch):
    s = make_server()                                              # mc runs it natively, mcserve in a container
    marker(s, runtime="docker", container="mcserve-pytest-a")
    monkeypatch.setattr(dk, "docker_path", lambda: "/usr/local/bin/docker")
    monkeypatch.setattr(dk, "_cache", {})
    monkeypatch.setattr(dk, "_silent", set())
    monkeypatch.setattr(dk, "quiet", lambda *a, **k: None)
    for act in (lambda: s.require_stopped("restore a backup"), lambda: backups.make_backup(s), lambda: servers.stop(s)):
        with pytest.raises(Fail, match="Docker isn't answering"):
            act()
    sent = []
    monkeypatch.setattr(core.Server, "_mc_up", lambda self, sessions=None: True)       # mc's own session is there for all to see
    monkeypatch.setattr(core.Server, "run", lambda self, command, **k: sent.append(command) or "")
    servers.stop(s, backup=False, wait=False)
    assert sent == ["stop"]                                        # so stopping it still works


# ----- settings of a world whose console mc can't reach -----
class MuteRcon:
    def command(self, command, timeout=None):
        raise RconTimeout("no answer")


@pytest.mark.parametrize("rcon", [None, MuteRcon()], ids=["rcon-off", "rcon-silent"])
def test_mc_set_shows_dashes_for_game_rules_it_cannot_read(live, typed, monkeypatch, rcon):
    monkeypatch.setattr(core, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(core.Server, "rcon", lambda self: rcon)
    asked, real = [], core.Server.run
    monkeypatch.setattr(core.Server, "run", lambda self, command, **k: asked.append(command) or real(self, command, **k))
    result = CliRunner().invoke(cli.app, ["-s", live.name, "set"])
    assert result.exit_code == 0, result.output
    assert "keep_inventory" in result.output and "Game rules couldn't be read" in result.output
    assert len(asked) == 1 and typed == []                          # one refusal is enough: not one wait per rule


def test_a_setting_that_cannot_be_applied_live_is_reported_as_saved(live, typed, monkeypatch):
    monkeypatch.setattr(core, "port_open", lambda *a, **k: True)
    result = CliRunner().invoke(cli.app, ["-s", live.name, "set", "difficulty", "hard"])
    said = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert live.prop("difficulty") == "hard"
    assert "is saved, but mc couldn't apply it" in said and "Restart to apply" not in said      # mc can't restart this one


def test_a_failed_live_change_on_mcs_own_server_asks_for_a_restart(make_server, monkeypatch):
    s = make_server()

    def mute(self, command, **k):
        raise Fail("no answer")

    monkeypatch.setattr(core.Server, "accepting", lambda self: True)
    monkeypatch.setattr(core.Server, "run", mute)
    assert settings_schema.apply(s, "difficulty", "hard") == "restart" and s.prop("difficulty") == "hard"
