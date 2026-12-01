"""Cross-platform and Windows 11 compatibility tests for mcctl."""
import io
import json
import os
import shutil
import subprocess
import types
import zipfile

import pytest

from mcctl import agent, core, platform, provision, servers, winrunner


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
