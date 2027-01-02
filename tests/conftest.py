"""Point mcctl at a throwaway MC_HOME before it is imported, and give tests fake servers."""
import errno
import getpass
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="mc-test-home-"))
os.environ["MC_HOME"] = str(HOME)
os.environ["MC_NO_MENUBAR"] = "1"        # a test that starts a server must never pop up a real menu bar icon
os.environ["MC_NO_RELAY"] = "1"          # ... and must never open a port on the Wi-Fi ("Friends on my Wi-Fi")
# Any tmux a test (or a program it starts) really runs gets its own empty socket folder: never the person's running worlds.
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)
os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="mc-t-")
# ... and no test may touch the ports a real world is using on this machine: to a test they are simply closed and taken.
OFF_LIMITS = {*range(25565, 25580), *range(24454, 24458)}     # game, console and voice ports of real worlds


def _keep_off(name, answer):
    real = getattr(socket.socket, name)

    def guarded(self, address, *rest):
        if isinstance(address, tuple) and len(address) > 1 and address[1] in OFF_LIMITS:
            return answer()
        return real(self, address, *rest)
    setattr(socket.socket, name, guarded)


def _raise(error):
    raise error


_keep_off("connect", lambda: _raise(ConnectionRefusedError(errno.ECONNREFUSED, "a port tests may not touch")))
_keep_off("connect_ex", lambda: errno.ECONNREFUSED)
_keep_off("bind", lambda: _raise(OSError(errno.EADDRINUSE, "a port tests may not touch")))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

# The RAM the machine has decides which sizes the new-server dialog offers and what `mc set ram_gb` accepts (total - 4 GB).
# Pin it before anything else imports mcctl, so a small CI runner and a big laptop run the same tests.
from mcctl import platform as _platform  # noqa: E402

_platform.total_ram_gb = lambda: 32

from mcctl import core  # noqa: E402

core_scan_java = core._scan_java          # the real one, for the tests about it


@pytest.fixture(autouse=True)
def no_real_tmux(monkeypatch):
    """Tests never talk to a real tmux (the machine's own sessions must not leak in, and a runner may have none). With no tmux mc sees no sessions."""
    monkeypatch.setattr(core, "TMUX", "/nonexistent/tmux")


@pytest.fixture(autouse=True)
def no_real_java(monkeypatch):
    """Tests never look at the Java processes of this machine. One that is about them calls core_scan_java itself."""
    monkeypatch.setattr(core, "_scan_java", lambda: {})
    monkeypatch.setattr(core, "_JAVA", (0.0, {}))


@pytest.fixture(autouse=True)
def no_real_docker(monkeypatch):
    """Tests never run the real docker (a machine with Docker running would pull images and touch its containers). A test that needs a
    docker answer patches `container.docker`/`require`/... itself; one that forgot gets "Docker isn't installed" on every machine."""
    from mcctl import container
    monkeypatch.setattr(container, "docker_path", lambda: None)


@pytest.fixture(autouse=True)
def no_real_ollama(monkeypatch):
    """Tests never talk to the Ollama running on this machine, and don't care whether one is installed. A test that needs a model
    points `llm.PORT` at its own stand-in."""
    from mcctl import llm
    monkeypatch.setattr(llm, "PORT", 1)                  # nothing listens there
    monkeypatch.setattr(llm, "host_app", lambda: None)


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    """A test never shows a real notification: on a Mac that is osascript, which pops up on a laptop and can hang on a CI runner with no desktop."""
    from mcctl import platform
    monkeypatch.setattr(platform, "notify", lambda title, message: None)


@pytest.fixture(autouse=True)
def clean_home():
    from mcctl import platform
    platform._ttl_cache.clear()              # lan_ip / vpn_active are cached for a few seconds: never carry one test's answer into the next
    for sub in ("servers", "backups", "tunnel", "logs"):
        shutil.rmtree(HOME / sub, ignore_errors=True)
        (HOME / sub).mkdir()
    for f in (".mc-settings.json", ".mc-events.jsonl", ".mc-metrics.jsonl", ".mc-voice.json", ".mc-menubar.json"):
        (HOME / f).unlink(missing_ok=True)
    yield


@pytest.fixture
def assert_owner_only():
    """A file holding a secret is closed to other users: mode 600, or on Windows an access list that names this user, inherits
    nothing from the folder and grants nothing to Everyone or the Users groups. (SYSTEM and Administrators stay on it; an
    administrator can take any file anyway, and backup and antivirus run as SYSTEM.)"""
    def check(path):
        if sys.platform != "win32":
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            return
        listing = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
        lines = [ln.strip() for ln in listing.split("\n\n")[0].replace(str(path), "", 1).splitlines() if ln.strip()]
        who = [ln.rsplit(":(", 1)[0].lower() for ln in lines]
        assert any(w.endswith("\\" + getpass.getuser().lower()) for w in who), listing
        assert not any("(i)" in ln.lower() for ln in lines), listing
        broad = {"everyone", "builtin\\users", "nt authority\\authenticated users", "nt authority\\interactive"}
        assert not any(w in broad or w.endswith("\\domain users") for w in who), listing
    return check


@pytest.fixture
def make_server():
    def make(name="pytest-a", props=None, **inst):
        d = HOME / "servers" / name
        d.mkdir(parents=True)
        data = {"name": name, "mc_version": "26.3", "loader": "fabric", "java_major": 25, "port": 25565}
        data.update(inst)
        (d / "instance.json").write_text(json.dumps(data))
        base = {"server-port": data["port"], "difficulty": "easy", "view-distance": "10", "white-list": "true",
                "online-mode": "false"}
        base.update(props or {})
        (d / "server.properties").write_text("".join(f"{k}={v}\n" for k, v in base.items()))
        return core.Server(name)
    return make
