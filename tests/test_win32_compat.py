"""Cross-platform and Windows 11 compatibility tests for mcctl."""
import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import time
import types
import zipfile
from pathlib import Path

import psutil
import pytest

from mcctl import agent, core, platform, provision, servers, winrunner

REPO = Path(__file__).resolve().parent.parent


def a_copy_of_mc(folder):
    """mc's code as a clone has it, so that an agent started for real keeps its files out of this checkout."""
    shutil.copytree(REPO / "mcctl", folder / "mcctl", ignore=shutil.ignore_patterns("__pycache__"))
    for script in REPO.glob("*.py"):
        shutil.copy(script, folder)
    return folder


def wait_for(condition, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.2)
    return False


def agent_started(app):
    log = app / "logs" / "agent.log"
    return log.exists() and "agent started" in log.read_text(errors="replace")


def processes_from(folder):
    return [p for p in psutil.process_iter(["cmdline"]) if any(str(folder) in a for a in p.info["cmdline"] or [])]


def windows_agent_in(app, monkeypatch):
    monkeypatch.setattr(agent.platform, "IS_MAC", False)
    monkeypatch.setattr(agent.platform, "IS_WIN", True)
    monkeypatch.setattr(agent, "ROOT", app)
    monkeypatch.setattr(agent, "LOG_FILE", app / "logs" / "agent.log")


def test_platform_windows_helpers(tmp_path, monkeypatch):
    monkeypatch.setattr(platform, "IS_MAC", False)
    monkeypatch.setattr(platform, "IS_LINUX", False)
    monkeypatch.setattr(platform, "IS_WIN", True)
    monkeypatch.setattr(platform._platform, "machine", lambda: "AMD64")
    assert platform.java_target() == ("windows", "x64")

    java_exe = tmp_path / "jdk-21" / "bin" / "java.exe"
    java_exe.parent.mkdir(parents=True)
    java_exe.write_text("")
    assert java_exe in list(platform.java_bins(tmp_path))

    monkeypatch.setattr(platform.psutil, "net_if_stats", lambda: {"WireGuard Tunnel": types.SimpleNamespace(isup=True)})
    assert platform._vpn_active() is True

    calls = []
    monkeypatch.setattr(platform.shutil, "which", lambda name: "C:\\Windows\\System32\\clip.exe" if name == "clip" else None)
    monkeypatch.setattr(platform.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    assert platform.copy_to_clipboard("mc.example:25565") is True
    assert calls[0][0] == ["clip"]


def test_tail_file_returns_recent_lines(tmp_path, capsys):
    log = tmp_path / "latest.log"
    log.write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")
    platform.tail_file(log, lines=2, follow=False)
    out = capsys.readouterr().out
    assert out == "line3\nline4\n"


def test_provision_extracts_windows_zip_runtime(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(provision, "RUNTIME", runtime)
    monkeypatch.setattr(provision.platform, "IS_MAC", False)
    monkeypatch.setattr(provision.platform, "IS_LINUX", False)
    monkeypatch.setattr(provision.platform, "IS_WIN", True)
    monkeypatch.setattr(provision.platform._platform, "machine", lambda: "AMD64")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("jdk-21-jre/bin/java.exe", "stub")
        z.writestr("jdk-21-jre/release", 'JAVA_VERSION="21.0.5"\n')
    zip_bytes = buf.getvalue()

    def fake_download(_url, dest):
        with open(dest, "wb") as f:
            f.write(zip_bytes)
        return dest

    monkeypatch.setattr(provision, "download", fake_download)
    java = provision.ensure_java(21)
    assert java == runtime / "jdk-21-jre" / "bin" / "java.exe"


def test_winrunner_lifecycle_and_server_dispatch(make_server, monkeypatch):
    s = make_server("win-srv")
    monkeypatch.setattr(platform, "IS_MAC", False)
    monkeypatch.setattr(platform, "IS_WIN", True)
    monkeypatch.setattr(servers.provision, "ensure_java", lambda _major: s.dir / "java.exe")
    monkeypatch.setattr(core.Server, "ensure_rcon", lambda self, _others=(): None)

    spawned = []
    monkeypatch.setattr(winrunner.subprocess, "Popen", lambda argv, **kw: spawned.append(argv) or types.SimpleNamespace(pid=4242))

    servers.start(s, wait=False)
    assert spawned and "-m" in spawned[0] and "mcctl.winrunner" in spawned[0]

    s.state_dir.mkdir(exist_ok=True)
    winrunner.pid_file(s).write_text(json.dumps({"pid": 1001, "java_pid": 1002}))
    monkeypatch.setattr(
        winrunner.psutil,
        "Process",
        lambda pid: types.SimpleNamespace(
            pid=pid,
            is_running=lambda: True,
            status=lambda: "running",
            cmdline=lambda: ["java.exe"] if pid == 1002 else ["python.exe", "-m", "mcctl.winrunner"],
            name=lambda: "java.exe" if pid == 1002 else "python.exe",
            kill=lambda: None,
        ),
    )
    assert s.up() is True
    assert s.java_pid() == 1002

    s.send("say hello")
    assert "say hello\n" in winrunner.cmd_queue_file(s).read_text(encoding="utf-8")

    servers.kill(s)
    assert not winrunner.pid_file(s).exists()


def test_windows_schtasks_agent_management(tmp_path, monkeypatch):
    monkeypatch.setattr(agent.platform, "IS_MAC", False)
    monkeypatch.setattr(agent.platform, "IS_WIN", True)
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "logs" / "agent.log")

    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        out = "Status: Running\n" if "/FO" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(agent.subprocess, "run", fake_run)
    agent.install()
    assert agent.agent_installed() is True
    assert agent.agent_running() is True
    agent.uninstall()
    verbs = [c[1] for c in calls if c[0] == "schtasks"]
    assert "/Create" in verbs and "/Query" in verbs and "/Delete" in verbs


def test_the_lock_file_is_outside_the_folder_that_delete_and_rename_move(make_server, monkeypatch):
    """Windows can't move a folder with an open file in it."""
    monkeypatch.setattr(platform, "IS_WIN", True)
    s = make_server()
    lock = platform.lock_path(s.dir / ".mc-lock", core.ROOT)
    assert lock.parent == core.ROOT / ".mc-locks"
    with s.op_lock("renaming"):
        assert not (s.dir / ".mc-lock").exists()
        assert json.loads(lock.read_text())["what"] == "renaming"
    shutil.rmtree(s.dir)
    with pytest.raises(core.Fail, match="doesn't exist any more"):         # the lock file still opens: the folder is checked too
        with s.op_lock("stopping"):
            pass


def test_windows_locks_a_byte_past_the_note_of_who_holds_it(tmp_path, monkeypatch):
    seen = []
    fake = types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_UNLCK=0,
                                 locking=lambda fd, mode, n: seen.append((os.lseek(fd, 0, os.SEEK_CUR), mode, n)))
    monkeypatch.setattr(platform, "fcntl", None)
    monkeypatch.setattr(platform, "msvcrt", fake)
    fd = os.open(tmp_path / "x.lock", os.O_RDWR | os.O_CREAT)
    try:
        platform.lock_fd(fd)
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0                           # the holder's note is written from the start
        platform.unlock_fd(fd)
    finally:
        os.close(fd)
    assert seen == [(platform.WIN_LOCK_BYTE, 2, 1), (platform.WIN_LOCK_BYTE, 0, 1)]


def test_a_secret_file_gets_a_one_user_access_list(tmp_path, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b'"pc\\someone","S-1-5-21-1-2-3-1001"\r\n', b"")
    monkeypatch.setattr(platform, "IS_WIN", True)
    monkeypatch.setattr(platform.subprocess, "run", run)
    platform._windows_sid.cache_clear()
    try:
        assert platform.make_private(tmp_path / "vpn.env") is True
    finally:
        platform._windows_sid.cache_clear()
    assert calls[-1][1:] == [str(tmp_path / "vpn.env"), "/inheritance:r", "/grant:r", "*S-1-5-21-1-2-3-1001:F"]


def test_the_registered_task_command_starts_the_agent_from_a_system_folder(tmp_path, monkeypatch):
    """Task Scheduler runs the command in a system folder with none of what mc.cmd sets (no PYTHONPATH, no MC_HOME), and mcctl is
    not installed in .venv. This takes the command mc registers and runs it that way, for real."""
    app = a_copy_of_mc(tmp_path / "my mc")
    windows_agent_in(app, monkeypatch)
    registered = []
    monkeypatch.setattr(agent, "_schtasks", lambda *args: registered.append(args) or subprocess.CompletedProcess(args, 0, "", ""))
    agent.install_windows_task()
    create = next(args for args in registered if args[0] == "/Create")
    command = create[create.index("/TR") + 1]
    argv = command if sys.platform == "win32" else [a.strip('"') for a in shlex.split(command, posix=False)]

    elsewhere = tmp_path / "System32"
    elsewhere.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "MC_HOME")}
    output = tmp_path / "output.txt"
    with output.open("w") as out:
        proc = subprocess.Popen(argv, cwd=elsewhere, env=env, stdout=out, stderr=out)
    try:
        wait_for(lambda: agent_started(app) or proc.poll() is not None)
        assert agent_started(app), f"{command}\n{output.read_text(errors='replace')}"
    finally:
        if proc.poll() is None:
            for p in [*psutil.Process(proc.pid).children(recursive=True), proc]:
                p.kill()
        proc.wait()


def test_the_task_scheduler_launcher_lets_the_agent_start_a_server(make_server, monkeypatch):
    """The agent starts a native server through `python -m mcctl.winrunner`, run in the server's folder, which finds mcctl only
    through the PYTHONPATH it inherits."""
    for name in ("PYTHONPATH", "MC_HOME"):
        monkeypatch.setenv(name, "")                 # so that monkeypatch puts back what was there before the launcher set it
        monkeypatch.delenv(name)
    monkeypatch.setattr(sys, "argv", [str(REPO / "mc_agent.py")])
    s = make_server()
    asked, runners = [], []

    def instead_of_the_agent(module, **kwargs):
        asked.append((module, sys.argv[1:], os.environ["MC_HOME"]))
        runners.append(psutil.Process(winrunner.spawn_server(s, [sys.executable, "-c", "pass"])))     # how the agent starts a server

    monkeypatch.setattr(runpy, "run_module", instead_of_the_agent)
    runpy.run_path(str(REPO / "mc_agent.py"), run_name="__main__")
    assert asked == [("mcctl", ["agent", "run"], str(REPO))]
    runners[0].wait(30)
    assert (s.state_dir / "exit").read_text() == "0", "the server runner never ran"


@pytest.mark.skipif(not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS")),
                    reason="registers a real scheduled task: only on a throwaway CI runner")
def test_task_scheduler_itself_starts_and_stops_the_agent(tmp_path_factory, monkeypatch):
    app = a_copy_of_mc(tmp_path_factory.mktemp("a b"))                # a space, and short: /TR takes at most 261 characters
    windows_agent_in(app, monkeypatch)
    monkeypatch.setattr(agent, "WIN_TASK_NAME", "mc-pytest-agent")
    try:
        agent.install()
        ran = wait_for(lambda: agent_started(app))
        assert ran, agent._schtasks("/Query", "/TN", agent.WIN_TASK_NAME, "/V", "/FO", "LIST").stdout
        agent.uninstall()
        assert wait_for(lambda: not processes_from(app), 20), "the agent outlived `mc agent uninstall`"
    finally:
        agent._schtasks("/Delete", "/F", "/TN", agent.WIN_TASK_NAME)
        for p in processes_from(app):
            p.kill()


def test_a_blocking_windows_lock_keeps_trying_until_it_gets_it(tmp_path, monkeypatch):
    held = [True] * 25                                       # the holder keeps it for 25 tries

    def locking(fd, mode, n):
        for _ in range(10 if mode == 1 else 1):              # as msvcrt: LK_LOCK tries ten times, LK_NBLCK once
            if not (held and held.pop()):
                return
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(platform, "fcntl", None)
    monkeypatch.setattr(platform, "msvcrt", types.SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_UNLCK=0, locking=locking))
    monkeypatch.setattr(platform.time, "sleep", lambda seconds: None)
    fd = os.open(tmp_path / "x.lock", os.O_RDWR | os.O_CREAT)
    try:
        with pytest.raises(PermissionError):                 # not blocking: says so at once
            platform.lock_fd(fd)
        platform.lock_fd(fd, blocking=True)
    finally:
        os.close(fd)
    assert not held


HOLD_THE_LOCK = """
import sys, time
from mcctl import platform
f = open(sys.argv[1], "w+")
platform.lock_fd(f.fileno())
print("held", flush=True)
time.sleep(float(sys.argv[2]))
"""


def test_a_blocking_lock_outwaits_a_slow_holder(tmp_path):
    """The real lock of this system. msvcrt's own blocking mode gives up after ten tries a second apart."""
    lock = tmp_path / "rcon.lock"
    holder = subprocess.Popen([sys.executable, "-c", HOLD_THE_LOCK, str(lock), "13"], cwd=REPO, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline() == "held\n"
        with open(lock, "w+") as f:
            platform.lock_fd(f.fileno(), blocking=True)
            platform.unlock_fd(f.fileno())
    finally:
        holder.kill()
        holder.wait()

