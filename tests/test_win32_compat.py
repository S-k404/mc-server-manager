"""Cross-platform and Windows 11 compatibility tests for mcctl."""
import base64
import io
import json
import os
import re
import runpy
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
import types
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import psutil
import pytest

from mcctl import agent, core, platform, provision, servers, winrunner
from mcctl.core import Fail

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

    checked = []

    def fake_download(_url, dest, sha256_expected=None):
        checked.append(sha256_expected)
        with open(dest, "wb") as f:
            f.write(zip_bytes)
        return dest

    monkeypatch.setattr(provision, "adoptium_jre", lambda *a: ("https://example.invalid/jre.zip", "ab" * 32))
    monkeypatch.setattr(provision, "download", fake_download)
    java = provision.ensure_java(21)
    assert java == runtime / "jdk-21-jre" / "bin" / "java.exe"
    assert checked == ["ab" * 32]                                          # the zip is verified like the tar.gz is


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


# Java 8 class `Sleep` that reads server-port from server.properties, opens a ServerSocket there, and sleeps 120s
SLEEP_CLASS_B64 = (
    b"yv66vgAAADQAUQoAFwAkBwAlBwAmCAAnCgADACgKAAIAKQoAAgAqCAArCgAsAC0KACwALgoALAAvCgAwADEKAAIAMgcAMwoADgA0"
    b"BwA1CgAQADYFAAAAAAAB1MAKADcAOAoAEAAyBwA5BwA6AQAGPGluaXQ+AQADKClWAQAEQ29kZQEAD0xpbmVOdW1iZXJUYWJsZQEA"
    b"BG1haW4BABYoW0xqYXZhL2xhbmcvU3RyaW5nOylWAQANU3RhY2tNYXBUYWJsZQcAOwEACkV4Y2VwdGlvbnMHADwBAApTb3VyY2VG"
    b"aWxlAQAKU2xlZXAuamF2YQwAGAAZAQAWamF2YS9pby9CdWZmZXJlZFJlYWRlcgEAEmphdmEvaW8vRmlsZVJlYWRlcgEAEXNlcnZl"
    b"ci5wcm9wZXJ0aWVzDAAYAD0MABgAPgwAPwBAAQAMc2VydmVyLXBvcnQ9BwBBDABCAEMMAEQARQwARgBABwBHDABIAEkMAEoAGQEA"
    b"E2phdmEvbGFuZy9UaHJvd2FibGUMAEsATAEAFWphdmEvbmV0L1NlcnZlclNvY2tldAwAGABNBwBODABPAFABAAVTbGVlcAEAEGph"
    b"dmEvbGFuZy9PYmplY3QBABNbTGphdmEvbGFuZy9TdHJpbmc7AQATamF2YS9sYW5nL0V4Y2VwdGlvbgEAFShMamF2YS9sYW5nL1N0"
    b"cmluZzspVgEAEyhMamF2YS9pby9SZWFkZXI7KVYBAAhyZWFkTGluZQEAFCgpTGphdmEvbGFuZy9TdHJpbmc7AQAQamF2YS9sYW5n"
    b"L1N0cmluZwEACnN0YXJ0c1dpdGgBABUoTGphdmEvbGFuZy9TdHJpbmc7KVoBAAlzdWJzdHJpbmcBABUoSSlMamF2YS9sYW5nL1N0"
    b"cmluZzsBAAR0cmltAQARamF2YS9sYW5nL0ludGVnZXIBAAhwYXJzZUludAEAFShMamF2YS9sYW5nL1N0cmluZzspSQEABWNsb3Nl"
    b"AQANYWRkU3VwcHJlc3NlZAEAGChMamF2YS9sYW5nL1Rocm93YWJsZTspVgEABChJKVYBABBqYXZhL2xhbmcvVGhyZWFkAQAFc2xl"
    b"ZXABAAQoSilWACEAFgAXAAAAAAACAAEAGAAZAAEAGgAAAB0AAQABAAAABSq3AAGxAAAAAQAbAAAABgABAAAAAwAJABwAHQACABoA"
    b"AAEyAAUABQAAAHkRY908uwACWbsAA1kSBLcABbcABk0stgAHWU7GABwtEgi2AAmZ//EtEAy2AAq2AAu4AAw8p//hLLYADacAFU4s"
    b"tgANpwALOgQtGQS2AA8tv7sAEFkbtwARTRQAErgAFCy2ABWnABVOLLYAFacACzoELRkEtgAPLb+xAAQAFQA3AD4ADgA/AEMARgAO"
    b"AFkAXwBmAA4AZwBrAG4ADgACABsAAAAyAAwAAAAFAAQABgAVAAgAHgAJACcACgA3AA0APgAGAFAADgBZAA8AXwAQAGYADgB4ABEA"
    b"HgAAAE8ACv0AFQEHAAIhRgcADv8ABwAEBwAfAQcAAgcADgABBwAOB/kAAf8AFQADBwAfAQcAEAABBwAO/wAHAAQHAB8BBwAQBwAO"
    b"AAEHAA4H+QABACAAAAAEAAEAIQABACIAAAACACM="
)


def _agent_processes_from(folder):
    out = []
    for p in psutil.process_iter(["cmdline"]):
        cmd = " ".join(p.info["cmdline"] or [])
        if str(folder) in cmd and "winrunner" not in cmd:
            out.append(p)
    return out


def _scheduled_agent_processes_from(folder):
    """The scheduled agent itself (`mc_agent.py` in `folder`), not the servers it started: a server's java.exe also has the app
    folder in its command line, and it is meant to outlive the agent."""
    return [p for p in _agent_processes_from(folder) if "mc_agent.py" in " ".join(p.info["cmdline"] or [])]


def _describe(procs):
    return [(p.pid, " ".join(p.info["cmdline"] or [])[:200]) for p in procs]


def _pick_ci_jdk():
    candidates = [
        os.environ.get("JAVA_HOME_25_X64"),
        os.environ.get("JAVA_HOME_21_X64"),
        os.environ.get("JAVA_HOME_17_X64"),
        os.environ.get("JAVA_HOME"),
    ]
    java_bin = shutil.which("java")
    if java_bin:
        candidates.append(str(Path(java_bin).resolve().parent.parent))
    for root in candidates:
        if not root:
            continue
        p = Path(root)
        rel = p / "release"
        if (p / "bin" / "java.exe").exists() and rel.exists():
            m = re.search(r'JAVA_VERSION="(\d+)', rel.read_text(encoding="utf-8", errors="replace"))
            if m and int(m.group(1)) >= 17:
                return p, int(m.group(1))
    return None, None


def _free_tcp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _kill_pid_tree(pid):
    if not pid:
        return
    try:
        proc = psutil.Process(int(pid))
        for child in [*proc.children(recursive=True), proc]:
            try:
                child.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass


@pytest.mark.skipif(not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS")),
                    reason="registers a real scheduled task: only on a throwaway CI runner")
def test_scheduled_task_has_no_time_limit_or_battery_restrictions(tmp_path_factory, monkeypatch):
    app = a_copy_of_mc(tmp_path_factory.mktemp("a b"))
    windows_agent_in(app, monkeypatch)
    monkeypatch.setattr(agent, "WIN_TASK_NAME", "mc-pytest-agent-settings")
    try:
        agent.install()
        raw = subprocess.run(
            ["schtasks", "/Query", "/TN", agent.WIN_TASK_NAME, "/XML"],
            capture_output=True,
            check=True,
        ).stdout
        text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw else raw.decode("utf-8", errors="replace")
        root = ET.fromstring(text.lstrip("\ufeff"))
        ns = {"t": root.tag.split("}")[0].strip("{")} if "}" in root.tag else {}
        prefix = "t:" if ns else ""
        limit = root.findtext(f".//{prefix}Settings/{prefix}ExecutionTimeLimit", namespaces=ns)
        disallow_batt = root.findtext(f".//{prefix}Settings/{prefix}DisallowStartIfOnBatteries", namespaces=ns)
        stop_batt = root.findtext(f".//{prefix}Settings/{prefix}StopIfGoingOnBatteries", namespaces=ns)
        assert limit == "PT0S", text
        assert disallow_batt == "false", text
        assert stop_batt == "false", text
    finally:
        agent._schtasks("/End", "/TN", agent.WIN_TASK_NAME)
        agent._schtasks("/Delete", "/F", "/TN", agent.WIN_TASK_NAME)
        for p in _agent_processes_from(app):
            p.kill()


@pytest.mark.skipif(not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS")),
                    reason="registers a real scheduled task: only on a throwaway CI runner")
def test_scheduled_task_restarts_when_mc_code_changes(tmp_path_factory, monkeypatch):
    app = a_copy_of_mc(tmp_path_factory.mktemp("a b"))
    (app / ".mc-settings.json").write_text(json.dumps({"vpn_desired": True}), encoding="utf-8")
    windows_agent_in(app, monkeypatch)
    monkeypatch.setattr(agent, "WIN_TASK_NAME", "mc-pytest-agent-reload")
    log = app / "logs" / "agent.log"
    try:
        agent.install()
        assert wait_for(lambda: log.exists() and log.read_text(errors="replace").count("agent started") >= 1, 45)
        target = app / "mcctl" / "core.py"
        now = time.time() + 10
        os.utime(target, (now, now))
        assert wait_for(
            lambda: "mcctl code changed; restarting the agent" in log.read_text(errors="replace")
            and log.read_text(errors="replace").count("agent started") >= 2,
            70,
        ), log.read_text(errors="replace")
        assert agent.agent_running() is True
    finally:
        agent._schtasks("/End", "/TN", agent.WIN_TASK_NAME)
        agent._schtasks("/Delete", "/F", "/TN", agent.WIN_TASK_NAME)
        for p in _agent_processes_from(app):
            p.kill()


@pytest.mark.skipif(not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS")),
                    reason="registers a real scheduled task: only on a throwaway CI runner")
def test_uninstall_keeps_agent_started_servers_running(tmp_path_factory, monkeypatch):
    jdk_root, java_major = _pick_ci_jdk()
    assert jdk_root is not None, "no JDK >= 17 found on runner"

    app = a_copy_of_mc(tmp_path_factory.mktemp("a b"))
    (app / "runtime").mkdir()
    jdk_link = app / "runtime" / "jdk"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(jdk_link), str(jdk_root)], check=True)

    srv = app / "servers" / "srv"
    srv.mkdir(parents=True)
    port = _free_tcp_port()
    rcon_port = _free_tcp_port()
    (srv / "instance.json").write_text(
        json.dumps(
            {
                "name": "srv",
                "mc_version": "26.3",
                "loader": "vanilla",
                "java_major": java_major,
                "port": port,
                "rcon_port": rcon_port,
                "ram_gb": 1,
                "autostart": True,
            }
        ),
        encoding="utf-8",
    )
    (srv / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    (srv / "server.properties").write_text(
        f"server-port={port}\nenable-rcon=true\nrcon.password=testpassword1234567890\n"
        f"rcon.port={rcon_port}\nbroadcast-rcon-to-ops=false\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(srv / "server.jar", "w") as z:
        z.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nMain-Class: Sleep\n\n")
        z.writestr("Sleep.class", base64.b64decode(SLEEP_CLASS_B64))

    windows_agent_in(app, monkeypatch)
    monkeypatch.setattr(agent, "WIN_TASK_NAME", "mc-pytest-agent-srv")
    pid_file = srv / ".mc" / "pid"
    pid_info = {}
    # The agent autostarts only after a boot it can tell (a saved boot time unlike this one; see agent.fresh_boot).
    (app / ".mc-agent.json").write_text(json.dumps({"boot": 0}), encoding="utf-8")
    try:
        agent.install()
        assert wait_for(lambda: pid_file.exists(), 45), (app / "logs" / "agent.log").read_text(errors="replace")
        pid_info = json.loads(pid_file.read_text(encoding="utf-8"))
        assert wait_for(
            lambda: psutil.pid_exists(pid_info.get("pid", 0)) and psutil.pid_exists(pid_info.get("java_pid", 0)),
            15,
        ), pid_info

        agent.uninstall()
        assert wait_for(lambda: not _scheduled_agent_processes_from(app), 20), (
            "the agent outlived `mc agent uninstall`: " + repr(_describe(_scheduled_agent_processes_from(app)))
        )

        runner = pid_info["pid"]
        java_pid = pid_info["java_pid"]
        assert psutil.pid_exists(runner) and psutil.Process(runner).is_running(), (
            "mc agent uninstall killed winrunner; still running under the app folder: " + repr(_describe(_agent_processes_from(app)))
        )
        assert psutil.pid_exists(java_pid) and psutil.Process(java_pid).is_running(), "mc agent uninstall killed the Minecraft server"
        assert not (srv / ".mc" / "exit").exists()
    finally:
        agent._schtasks("/End", "/TN", agent.WIN_TASK_NAME)
        agent._schtasks("/Delete", "/F", "/TN", agent.WIN_TASK_NAME)
        for p in _agent_processes_from(app):
            p.kill()
        _kill_pid_tree(pid_info.get("java_pid"))
        _kill_pid_tree(pid_info.get("pid"))
        if jdk_link.exists():
            subprocess.run(["cmd", "/c", "rmdir", str(jdk_link)], check=False)


def test_relax_windows_task_xml_clears_time_limit_and_battery_caps():
    sample = (
        '\ufeff<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>false</StartWhenAvailable>\n"
        "    <ExecutionTimeLimit>PT72H</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        "</Task>\n"
    )
    updated = agent._relax_windows_task_xml(sample)
    root = ET.fromstring(updated)
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.findtext(".//t:Settings/t:ExecutionTimeLimit", namespaces=ns) == "PT0S"
    assert root.findtext(".//t:Settings/t:DisallowStartIfOnBatteries", namespaces=ns) == "false"
    assert root.findtext(".//t:Settings/t:StopIfGoingOnBatteries", namespaces=ns) == "false"
    children = [el.tag.split("}", 1)[1] for el in root.find("t:Settings", namespaces=ns)]
    assert children.index("DisallowStartIfOnBatteries") < children.index("StopIfGoingOnBatteries")
    assert children.index("ExecutionTimeLimit") < children.index("Priority")


def test_mc_agent_launcher_reloads_mcctl_on_code_change_exit(tmp_path, monkeypatch):
    app = tmp_path / "mc-app"
    app.mkdir()
    launcher = app / "mc_agent.py"
    launcher.write_text((REPO / "mc_agent.py").read_text(encoding="utf-8"), encoding="utf-8")
    state_file = app / ".mc-agent.json"
    runs = []

    def fake_run_module(module, **kwargs):
        runs.append(module)
        if len(runs) == 1:
            sys.modules["mcctl._reload_probe"] = types.ModuleType("mcctl._reload_probe")
            state_file.write_text(json.dumps({"reloaded": True}), encoding="utf-8")
            raise SystemExit(0)
        assert "mcctl._reload_probe" not in sys.modules
        state_file.write_text(json.dumps({}), encoding="utf-8")

    monkeypatch.setattr(runpy, "run_module", fake_run_module)
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    # the launcher sets MC_HOME/PYTHONPATH and edits sys.path for the whole process; undo that after the test so later tests
    # (and the subprocesses they start) don't inherit a folder that no longer exists
    monkeypatch.setenv("MC_HOME", os.environ.get("MC_HOME", ""))
    monkeypatch.setenv("PYTHONPATH", os.environ.get("PYTHONPATH", ""))
    monkeypatch.setattr(sys, "path", list(sys.path))
    saved_modules = {k: v for k, v in sys.modules.items() if k == "mcctl" or k.startswith("mcctl.")}
    try:
        runpy.run_path(str(launcher), run_name="__main__")
    finally:
        sys.modules.pop("mcctl._reload_probe", None)
        sys.modules.update(saved_modules)
    assert runs == ["mcctl", "mcctl"]


def test_winrunner_breaks_away_from_job_and_falls_back_on_permission_error(make_server, monkeypatch):
    s = make_server("breakaway")
    monkeypatch.setattr(winrunner.sys, "platform", "win32")
    flags_seen = []

    def fake_popen(argv, **kw):
        flags_seen.append(kw.get("creationflags", 0))
        if len(flags_seen) == 1:
            raise PermissionError(5, "Access is denied")
        return types.SimpleNamespace(pid=7777)

    monkeypatch.setattr(winrunner.subprocess, "Popen", fake_popen)
    assert winrunner.spawn_server(s, ["java.exe", "-jar", "server.jar"]) == 7777
    assert flags_seen == [
        winrunner.CREATE_FLAGS | winrunner.CREATE_BREAKAWAY_FROM_JOB,
        winrunner.CREATE_FLAGS,
    ]




def _registered_xml(args):
    """The task definition `schtasks /Create /XML <file>` was given, read while the file still exists."""
    raw = Path(args[args.index("/XML") + 1]).read_bytes()
    return ET.fromstring(raw.decode("utf-16").lstrip("﻿"))


def test_the_agent_task_is_registered_for_one_user_when_any_users_logon_is_refused(tmp_path, monkeypatch):
    """`schtasks /SC ONLOGON` means "when anyone logs on", and Windows lets only an administrator register that (shown with a real
    standard user on CI, below). A logon for one user is open to that user, so the task falls back to it."""
    app = a_copy_of_mc(tmp_path / "my mc")
    windows_agent_in(app, monkeypatch)
    monkeypatch.setattr(agent.platform, "windows_account", lambda: "PC\\someone", raising=False)
    calls, definitions = [], []

    def schtasks(*args):
        calls.append(args)
        if args[0] == "/Create" and "/SC" in args:
            return subprocess.CompletedProcess(args, 1, "", "ERROR: Access is denied.\r\n")
        if args[0] == "/Create" and "/XML" in args:
            definitions.append(_registered_xml(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(agent, "_schtasks", schtasks)
    agent.install_windows_task()

    assert len(definitions) == 1, calls
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    task = definitions[0]
    assert task.findtext("t:Triggers/t:LogonTrigger/t:UserId", namespaces=ns) == "PC\\someone"
    assert task.findtext("t:Principals/t:Principal/t:UserId", namespaces=ns) == "PC\\someone"
    assert task.findtext("t:Principals/t:Principal/t:LogonType", namespaces=ns) == "InteractiveToken"
    assert task.findtext("t:Principals/t:Principal/t:RunLevel", namespaces=ns) == "LeastPrivilege"
    assert task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=ns) == "PT0S"
    assert task.findtext("t:Settings/t:DisallowStartIfOnBatteries", namespaces=ns) == "false"
    assert task.findtext("t:Settings/t:StopIfGoingOnBatteries", namespaces=ns) == "false"
    assert task.findtext("t:Actions/t:Exec/t:Command", namespaces=ns) == agent.python_bin()
    assert task.findtext("t:Actions/t:Exec/t:Arguments", namespaces=ns) == f'"{app / "mc_agent.py"}"'
    assert any(c[0] == "/Run" for c in calls), "the agent was registered but not started"


def test_the_agent_task_says_why_when_neither_registration_is_allowed(tmp_path, monkeypatch):
    windows_agent_in(tmp_path, monkeypatch)
    monkeypatch.setattr(agent.platform, "windows_account", lambda: "PC\\someone", raising=False)
    refused = lambda *args: subprocess.CompletedProcess(args, 1, "", "ERROR: Access is denied.\r\n")  # noqa: E731
    monkeypatch.setattr(agent, "_schtasks", refused)
    with pytest.raises(Fail, match="Access is denied"):
        agent.install_windows_task()


def test_the_windows_account_is_asked_of_windows():
    account = platform.windows_account()
    if sys.platform != "win32":
        assert account is None
        return
    whoami = subprocess.run([os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "whoami.exe")],
                            capture_output=True, text=True).stdout.strip()
    assert "\\" in account and account.lower() == whoami.lower(), (account, whoami)


def _grant(user, path, rights):
    subprocess.run(["icacls", str(path), "/grant", f"{user}:(OI)(CI){rights}"], check=True, capture_output=True)


@pytest.mark.skipif(not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS")),
                    reason="makes a Windows user and registers a real scheduled task: only on a throwaway CI runner")
def test_a_user_without_administrator_rights_can_register_the_agent_task(tmp_path_factory, monkeypatch):
    """The CI runner is an administrator, so this makes an ordinary user (not in Administrators, medium integrity) and runs
    `mc agent install` as them. Not covered: the task firing at a real logon, which CI cannot do."""
    user = "mcpytestuser"
    password = "Zz9!" + secrets.token_hex(4)                         # at most 14 characters, or `net user` stops to ask
    task = "mc-pytest-agent-standard-user"
    app = a_copy_of_mc(tmp_path_factory.mktemp("a b"))
    subprocess.run(["net", "user", user, password, "/add"], check=True, capture_output=True)
    try:
        _grant(user, app, "M")
        for folder in {Path(sys.prefix), Path(sys.base_prefix)}:     # the interpreter and the packages it runs with
            _grant(user, folder, "RX")
        (app / "register.py").write_text(
            "import sys\nfrom pathlib import Path\nfrom mcctl import agent\n"
            "agent.ROOT = Path(sys.argv[1])\nagent.LOG_FILE = agent.ROOT / 'logs' / 'agent.log'\n"
            "agent.WIN_TASK_NAME = sys.argv[2]\nagent.install()\n"
        )
        out = app / "register-output.txt"
        (app / "register.bat").write_text(
            f'@echo off\nset MC_HOME={app}\nset PYTHONPATH={app}\n'
            f'"{sys.executable}" "{app / "register.py"}" "{app}" {task} > "{out}" 2>&1\necho exit=%errorlevel% >> "{out}"\n'
        )
        script = (
            "$p = ConvertTo-SecureString $env:MC_STD_PW -AsPlainText -Force; "
            "$c = New-Object System.Management.Automation.PSCredential($env:MC_STD_USER, $p); "
            "Start-Process -FilePath cmd.exe -ArgumentList '/c', ('\"' + $env:MC_STD_BAT + '\"') -Credential $c "
            "-LoadUserProfile -WorkingDirectory $env:MC_STD_DIR -Wait"
        )
        env = {**os.environ, "MC_STD_PW": password, "MC_STD_USER": user, "MC_STD_BAT": str(app / "register.bat"), "MC_STD_DIR": str(app)}
        ran = subprocess.run([shutil.which("pwsh") or "powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                             env=env, capture_output=True, text=True, timeout=240)
        output = out.read_text(errors="replace") if out.exists() else f"no output; {ran.stdout} {ran.stderr}"
        assert "exit=0" in output, output

        listing = subprocess.run(["schtasks", "/Query", "/TN", task, "/V", "/FO", "LIST"], capture_output=True, text=True)
        assert listing.returncode == 0, listing.stdout + listing.stderr
        assert re.search(rf"Run As User:\s+\S*{user}\b", listing.stdout), listing.stdout
        assert "At logon time" in listing.stdout, listing.stdout
        definition = subprocess.run(["schtasks", "/Query", "/TN", task, "/XML"], capture_output=True).stdout
        text = agent._decode_schtasks_output(definition)
        assert "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in text, text
        assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in text, text
    finally:
        agent._schtasks("/End", "/TN", task)
        agent._schtasks("/Delete", "/F", "/TN", task)
        for p in processes_from(app):
            p.kill()
        subprocess.run(["net", "user", user, "/delete"], capture_output=True)


# ---------- what the newer features must not assume ----------
# Windows has no fcntl, no pwd/termios and no SIGALRM. Every module (menubar.py included: starting a server imports it) has to load
# without them.
IMPORT_EVERYTHING = """
import importlib, pkgutil, sys
import http.client, pathlib, plistlib, shutil, ssl, subprocess, tarfile, tempfile, urllib.request, zipfile
import psutil, rich, textual, typer
for name in ("fcntl", "pwd", "termios", "grp", "resource"):
    sys.modules[name] = None                        # importing it now fails, as it does on Windows
import mcctl
for module in pkgutil.walk_packages(mcctl.__path__, "mcctl."):
    if module.name not in ("mcctl.__main__", "mcctl.menubar_mac"):
        importlib.import_module(module.name)
"""


def test_every_module_imports_without_the_posix_only_modules():
    done = subprocess.run([sys.executable, "-c", IMPORT_EVERYTHING], cwd=REPO, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-3000:]


def test_the_agent_loop_needs_no_alarm_signal_and_marks_a_reload_for_the_launcher(tmp_path, monkeypatch):
    """mc_agent.py starts the agent again only when the state file says it left to reload."""
    monkeypatch.setattr(agent, "ROOT", tmp_path)
    monkeypatch.setattr(agent, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(agent, "LOG_FILE", tmp_path / "agent.log")
    monkeypatch.delattr(agent.signal, "SIGALRM", raising=False)
    monkeypatch.delattr(agent.signal, "alarm", raising=False)
    monkeypatch.setattr(agent.signal, "signal", lambda *a: None)
    monkeypatch.setattr(agent, "tick", lambda state, first=False: state)
    stamps = iter([1, 2])
    monkeypatch.setattr(agent, "code_stamp", lambda: next(stamps))
    with pytest.raises(SystemExit) as left:
        agent.run_forever()
    assert left.value.code == 0
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["reloaded"] is True


def test_mc_agent_reload_restarts_the_scheduled_task(monkeypatch):
    monkeypatch.setattr(agent.platform, "IS_MAC", False)
    monkeypatch.setattr(agent.platform, "IS_WIN", True)
    calls = []
    monkeypatch.setattr(agent, "_schtasks", lambda *args: calls.append(args) or subprocess.CompletedProcess(args, 0, "", ""))
    agent.reload()
    assert [args[0] for args in calls] == ["/Query", "/End", "/Run"]
