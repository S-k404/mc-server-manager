"""Detached native Minecraft subprocess runner for Windows (no tmux required)."""
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

CREATE_BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

if sys.platform == "win32":
    CREATE_FLAGS = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        | CREATE_NO_WINDOW
    )
else:
    CREATE_FLAGS = 0


def pid_file(s):
    return s.state_dir / "pid"


def cmd_queue_file(s):
    return s.state_dir / "cmd.queue"


def read_pid_info(s):
    try:
        data = json.loads(pid_file(s).read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _alive_proc(pid, expected_tokens=("java", "mcctl", "python")):
    if not pid:
        return None
    try:
        proc = psutil.Process(int(pid))
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return None
        cmd = " ".join(proc.cmdline()).lower()
        name = proc.name().lower()
        if any(tok in cmd or tok in name for tok in expected_tokens):
            return proc
    except (psutil.Error, OSError, ValueError):
        return None
    return None


def is_running(s):
    info = read_pid_info(s)
    if _alive_proc(info.get("java_pid"), ("java",)):
        return True
    return _alive_proc(info.get("pid"), ("mcctl", "python")) is not None


def java_pid(s):
    info = read_pid_info(s)
    proc = _alive_proc(info.get("java_pid"), ("java",))
    if proc:
        return proc.pid
    runner = _alive_proc(info.get("pid"), ("mcctl", "python"))
    if not runner:
        return None
    try:
        for child in runner.children(recursive=True):
            if child.name().lower().startswith("java"):
                return child.pid
    except psutil.Error:
        return None
    return None


def send_command(s, command):
    s.state_dir.mkdir(exist_ok=True)
    with cmd_queue_file(s).open("a", encoding="utf-8") as f:
        f.write(command.rstrip("\r\n") + "\n")


def spawn_server(s, argv):
    s.state_dir.mkdir(exist_ok=True)
    pid_file(s).unlink(missing_ok=True)
    cmd_queue_file(s).write_text("", encoding="utf-8")
    cmd = [sys.executable, "-m", "mcctl.winrunner", str(s.dir), *argv]
    common = {
        "cwd": str(s.dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        try:
            proc = subprocess.Popen(cmd, creationflags=CREATE_FLAGS | CREATE_BREAKAWAY_FROM_JOB, **common)
        except OSError:
            proc = subprocess.Popen(cmd, creationflags=CREATE_FLAGS, **common)
    else:
        proc = subprocess.Popen(cmd, start_new_session=True, **common)
    return proc.pid


def kill_process(s):
    info = read_pid_info(s)
    for key, tokens in (("java_pid", ("java",)), ("pid", ("mcctl", "python"))):
        proc = _alive_proc(info.get(key), tokens)
        if proc:
            with contextlib.suppress(psutil.Error, OSError):
                proc.kill()
    pid_file(s).unlink(missing_ok=True)


def run_server_loop(server_dir, argv):
    """Wrap the Java server process, forwarding queued stdin lines and recording `.mc/exit`."""
    state_dir = Path(server_dir) / ".mc"
    state_dir.mkdir(exist_ok=True)
    queue = state_dir / "cmd.queue"
    if not queue.exists():
        queue.write_text("", encoding="utf-8")
    pos = queue.stat().st_size
    (state_dir / "exit").unlink(missing_ok=True)

    child_kwargs = {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    child = subprocess.Popen(
        argv,
        cwd=str(server_dir),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        **child_kwargs,
    )
    (state_dir / "pid").write_text(json.dumps({"pid": os.getpid(), "java_pid": child.pid, "started": time.time()}), encoding="utf-8")
    try:
        while child.poll() is None:
            try:
                size = queue.stat().st_size
                if size < pos:
                    pos = 0
                if size > pos:
                    with queue.open("rb") as f:
                        f.seek(pos)
                        chunk = f.read(size - pos)
                        pos += len(chunk)
                    if child.stdin:
                        child.stdin.write(chunk)
                        child.stdin.flush()
            except OSError:
                pass
            time.sleep(0.1)
    finally:
        rc = child.wait()
        (state_dir / "exit").write_text(str(rc), encoding="utf-8")
        with contextlib.suppress(OSError):
            (state_dir / "pid").unlink(missing_ok=True)
    return rc


def main():
    if len(sys.argv) < 3:
        raise SystemExit(2)
    raise SystemExit(run_server_loop(sys.argv[1], sys.argv[2:]))


if __name__ == "__main__":
    main()
