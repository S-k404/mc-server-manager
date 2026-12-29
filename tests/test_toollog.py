"""logs/mc.log (one line per result or warning), and the redaction that keeps secrets out of every log."""
import subprocess
import sys
from pathlib import Path

import pytest

from mcctl import atomic, cli, core, errlog, redact, support
from mcctl.core import Fail

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def toollog(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "LOG_FILE", tmp_path / "logs" / "mc.log")
    return core.LOG_FILE


def lines(path):
    return path.read_text().splitlines()


def test_ok_and_warn_each_add_a_line_with_time_pid_command_kind_and_text(toollog, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["mc", "backup", "main", "--secretflag"])
    core.ok("Backed up main")
    core.warn("Low disk")
    first, second = lines(toollog)
    stamp, pid, who, kind, text = first.split(" | ")
    assert len(stamp) == 19 and stamp[10] == "T" and pid.isdigit() and who == "mc backup main" and (kind, text) == ("ok", "Backed up main")
    assert second.endswith("| warn | Low disk") and "--secretflag" not in toollog.read_text()      # two command words, never the rest
    assert "Backed up main" in capsys.readouterr().out                                             # still shown as before


def test_secrets_and_addresses_never_reach_the_log(toollog):
    key = "+" + "A" * 42 + "="                                    # a WireGuard key may start with + or /
    core.warn(f"hook https://discord.com/api/webhooks/1/secretpart RCON_PASSWORD=hunter2 HTTPPROXY_PASSWORD: s3cret key {key} at 203.0.113.9 fe80::1:2")
    text = toollog.read_text()
    for secret in ("secretpart", "hunter2", "s3cret", key, "203.0.113.9", "fe80::1:2"):
        assert secret not in text
    assert "<discord webhook>" in text and "<key>" in text and "<ip>" in text


def test_a_newline_in_a_message_cannot_forge_a_second_log_line(toollog):
    core.ok("first\n2026-01-01T00:00:00 | 1 | mc fake | ok | forged")
    assert len(lines(toollog)) == 1


def test_the_log_rotates_at_its_limit_and_keeps_three_old_ones(toollog, monkeypatch):
    monkeypatch.setattr(core, "LOG_MAX", 400)
    for n in range(60):
        core.ok(f"line number {n} " + "x" * 30)
    folder = sorted(p.name for p in toollog.parent.iterdir())
    assert folder == ["mc.log", "mc.log.1", "mc.log.2", "mc.log.3"]
    assert toollog.stat().st_size <= 400 + 200 and "line number 59" in toollog.read_text()


def test_a_log_that_cannot_be_written_never_raises(monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "logs"
    blocker.write_text("a file where the folder should be")
    monkeypatch.setattr(core, "LOG_FILE", blocker / "mc.log")
    core.ok("still works")                                     # no exception
    core.warn("still works too")
    assert "still works" in capsys.readouterr().out
    assert atomic.append_log(blocker / "x.log", "text") is False
    monkeypatch.setattr(core, "append_log", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk on fire")))
    core.log_line("ok", "x")                                   # not even an unexpected error escapes


def test_the_error_handler_logs_failures_and_bugs_without_the_details(toollog, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(errlog, "LOG", tmp_path / "e" / "mc-errors.log")
    with pytest.raises(SystemExit):
        cli.handle_error(Fail("That name is taken."), ["create", "x"])
    with pytest.raises(SystemExit):
        cli.handle_error(RuntimeError("secret=abc123 exploded"), ["pw", "set", "alice", "hunter2"])
    capsys.readouterr()
    fail, bug = lines(toollog)
    assert fail.endswith("| fail | That name is taken.")
    assert bug.endswith("| bug | RuntimeError; see mc-errors.log") and "abc123" not in toollog.read_text()


def test_the_diagnostics_bundle_ends_its_tool_log_section_with_the_newest_lines(toollog, make_server):
    make_server()
    for n in range(60):
        core.ok(f"event {n}")
    text = support.bundle(log_lines=5)
    section = text.split("== Tool log (logs/mc.log, newest last) ==")[1].split("== Recent events ==")[0]
    assert "event 59" in section and "event 54" not in section and "event 55" in section
    toollog.unlink()
    assert "(no tool log yet)" in support.bundle()


# ---------- redaction ----------
def test_redaction_catches_names_that_end_in_password_and_keys_that_start_with_a_symbol():
    clean = redact.redact("RCON_PASSWORD=a HTTPPROXY_PASSWORD=b rcon.password=c webhook_token: d api-key=e")
    assert clean == "RCON_PASSWORD=<hidden> HTTPPROXY_PASSWORD=<hidden> rcon.password=<hidden> webhook_token: <hidden> api-key=<hidden>"
    for key in ("/" + "B" * 42 + "=", "+" + "C" * 42 + "=", "D" * 43 + "="):
        assert redact.redact(f"PrivateKey = {key}") == "PrivateKey = <key>"


def test_redaction_masks_ipv6_but_not_times_loopback_macs_or_versions():
    assert redact.redact("from 2001:db8::8a2e:370:7334 and fe80::1 and 2001:db8:0:0:0:0:0:1.") == "from <ip> and <ip> and <ip>."
    keep = "[12:30:00] [Server thread/INFO]: ::1 127.0.0.1 aa:bb:cc:dd:ee:ff Minecraft 1.21.4 12:30:00.123 Java::lang"
    assert redact.redact(keep) == keep


def test_support_redact_is_the_same_function():
    assert support.redact is redact.redact and support.REDACTIONS is redact.REDACTIONS


def test_the_error_log_does_not_import_the_heavy_modules():
    code = "import mcctl.errlog, sys; sys.exit(1 if 'mcctl.support' in sys.modules or 'mcctl.network' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-c", code], cwd=REPO).returncode == 0
