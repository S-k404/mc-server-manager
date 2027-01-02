"""Which tmux mc talks to, and what it does about a world that is running where that tmux can't see it.

Everything here uses throwaway tmux sockets in a throwaway folder and stand-in "Java" processes in throwaway worlds."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from mcctl import core, files, platform, servers
from mcctl.core import Fail

from conftest import core_scan_java

REAL_TMUX = platform.tmux_path()
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not (REAL_TMUX and shutil.which(REAL_TMUX)), reason="needs tmux")
# a stand-in for Java: a Python that only sleeps, started under the name "java"
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def is_java(proc):
    try:
        return os.path.basename(proc.cmdline()[0]) == "java"
    except Exception:                                  # noqa: BLE001 - another user's process
        return False


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def plain(*args):
    """tmux on an explicit throwaway socket, the way a person's own shell would run it."""
    return subprocess.run([REAL_TMUX, *args], capture_output=True, text=True, env=core.tmux_env())


@pytest.fixture
def sockets(monkeypatch):
    """A throwaway place for tmux: `default` (where mc must look) and `other` (the tmux a shell happens to be inside)."""
    folder = Path(tempfile.mkdtemp(prefix="mc-t-"))     # short: a socket's path has a small limit
    monkeypatch.setenv("TMUX_TMPDIR", str(folder))
    monkeypatch.setattr(core, "TMUX", REAL_TMUX)
    monkeypatch.setattr(core, "_SESSIONS", (0.0, frozenset()))
    other = folder / "other"
    assert plain("-S", str(other), "new-session", "-d", "-s", "shell", *SLEEP).returncode == 0
    monkeypatch.setenv("TMUX", f"{other},1,0")          # "mc is run from inside that tmux"
    monkeypatch.setenv("TMUX_PANE", "%0")
    yield folder, str(other)
    for sock in (str(other), core.default_tmux_socket()):
        assert sock.startswith((str(folder), os.path.realpath(folder)))       # only ever the throwaway servers
        plain("-S", sock, "kill-server")


def test_every_tmux_call_leaves_out_the_tmux_mc_is_inside(monkeypatch):
    seen = []
    monkeypatch.setenv("TMUX", "/somewhere/agents,1,0")
    monkeypatch.setenv("TMUX_PANE", "%3")
    monkeypatch.setenv("TMUX_TMPDIR", "/somewhere/else")
    monkeypatch.setattr(core.subprocess, "run", lambda argv, **kw: seen.append(kw["env"]) or subprocess.CompletedProcess(argv, 0, "", ""))
    core.tmux("list-sessions", capture=True)
    assert "TMUX" not in seen[0] and "TMUX_PANE" not in seen[0] and seen[0]["TMUX_TMPDIR"] == "/somewhere/else"


def test_from_inside_another_tmux_sessions_are_made_and_found_on_the_default_server(sockets):
    folder, other = sockets
    core.tmux("new-session", "-d", "-s", "mc-alpha", *SLEEP)
    assert "mc-alpha" in core.session_names()
    assert "mc-alpha" in plain("-S", core.default_tmux_socket(), "list-sessions").stdout
    assert "mc-alpha" not in plain("-S", other, "list-sessions").stdout


def test_the_console_is_attached_without_the_outer_tmux(make_server, monkeypatch):
    from mcctl import cli
    seen = {}
    s = make_server("alpha")
    monkeypatch.setenv("TMUX", "/somewhere/agents,1,0")
    monkeypatch.setattr(cli, "one", lambda: s)
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    monkeypatch.setattr(core.Server, "elsewhere", lambda self: None)
    monkeypatch.setattr(cli.os, "execve", lambda path, argv, env: seen.update(argv=argv, env=env))
    cli.console_cmd()
    assert seen["argv"][1:] == ["attach", "-t", "=mc-alpha"] and "TMUX" not in seen["env"]


# ---------- a world tmux doesn't know about ----------
@pytest.fixture
def real_java_scan(monkeypatch):
    monkeypatch.setattr(core, "_scan_java", core_scan_java)
    monkeypatch.setattr(core, "_is_java", is_java)


def start_stand_in(sock, world):
    """A "server" started from the other tmux: its Java works in the world's folder, and mc's own tmux knows nothing."""
    assert plain("-S", sock, "new-session", "-d", "-s", world.session, "-c", str(world.dir), "/bin/bash", "-c",
                 'exec -a java "$0" -c "import time; time.sleep(60)"', sys.executable).returncode == 0
    for _ in range(100):
        core._JAVA = (0.0, {})
        if world.stray():
            return world.stray()
        time.sleep(0.05)
    raise AssertionError("the stand-in never appeared")


def test_a_world_started_on_another_tmux_is_running_and_says_where(sockets, make_server, real_java_scan, monkeypatch):
    _, other = sockets
    world = make_server("alpha", port=free_port(), rcon_port=free_port())
    assert not world.up() and world.state() == "stopped"
    start_stand_in(other, world)
    assert world.up() and world.state() in ("starting", "running") and world.owner() == "elsewhere"
    assert world.java_pid() == world.stray()
    where = world.elsewhere()
    assert "another tmux server" in where and other in where and "attach -t mc-alpha" in where

    for act in (lambda: servers.start(world), lambda: servers.kill(world), lambda: world.require_stopped("upgrade it"),
                lambda: world.send("say hello")):
        with pytest.raises(Fail, match="another tmux server"):
            act()
    with pytest.raises(Fail, match="Stop"):
        files.save_text(world, "server.properties", "motd=x\n")
    assert "mc-alpha" not in core.session_names()       # nothing was started a second time
    assert world.stray()                                # ... and nothing was killed


def test_stop_still_works_for_such_a_world(sockets, make_server, real_java_scan, monkeypatch):
    _, other = sockets
    world = make_server("alpha", port=free_port())
    pid = start_stand_in(other, world)
    said = []

    def rcon_stop(self, command, wait=1.5, timeout=None):      # what the real server does with "stop" sent over RCON
        said.append(command)
        os.kill(pid, 15)
        return ""
    monkeypatch.setattr(core.Server, "run", rcon_stop)
    servers.stop(world, backup=False)
    assert said == ["stop"] and not world.up()


def test_a_java_mc_runs_itself_is_not_taken_for_a_running_world(make_server, real_java_scan):
    world = make_server("alpha")                         # an installer or a world upgrade runs in the folder, as a child
    child = subprocess.Popen(["java", *SLEEP[1:]], executable=sys.executable, cwd=world.dir)
    try:
        time.sleep(0.3)
        core._JAVA = (0.0, {})
        assert world.stray() is None and not world.up()
    finally:
        child.kill()
        child.wait()


def test_a_scan_for_java_is_kept_for_a_while_but_never_across_an_operation(make_server, monkeypatch):
    world, scans = make_server("alpha"), []
    monkeypatch.setattr(core, "_scan_java", lambda: scans.append(1) or {})
    for _ in range(5):
        world.stray()
    assert len(scans) == 1                               # a screen that asks over and over pays for one look
    with world.op_lock("testing"):
        world.stray()
    assert len(scans) == 2                               # ... but what is about to change a world looks again


def test_something_answering_on_the_worlds_port_blocks_changes(make_server, monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = listener.getsockname()[1]
        world = make_server("alpha", port=port)
        for act in (lambda: world.require_stopped("restore a backup"), lambda: files.save_text(world, "server.properties", "a=b\n")):
            with pytest.raises(Fail, match=f"Port {port} is answering"):
                act()
        twin = make_server("beta", port=port)            # unless another world that is running holds that port
        monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: self.name == twin.name)
        world.require_stopped("restore a backup")
