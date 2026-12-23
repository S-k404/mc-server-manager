"""`mc health` (the traffic-light report) and `mc sysinfo`. Offline: the console, the clock and the backups are faked."""
import os
import time
import zipfile
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mcctl import backups, core, events, health, moddoctor, platform, support
from mcctl.cli import app
from mcctl.core import Fail

TICK = "The game is running normally\nTarget tick rate: 20.0 per second.\nAverage time per tick: 12.5ms (Target: 50.0ms)\n" \
       "Percentiles: P50: 11.0ms P95: 20.0ms P99: 30.0ms"
SPARK = "TPS from last 5s, 10s, 1m, 5m, 15m:\n 20.0, 19.8, 14.2, *20.0, *20.0"


def at(hour, minute, second=0):
    """A fixed 'now' (today at that clock time) so the log's clock times can be compared with it."""
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, second, 0, 0, -1))


@pytest.fixture
def box(make_server, monkeypatch):
    s = make_server("main", props={"online-mode": "true", "white-list": "true"})
    w = SimpleNamespace(server=s, state="running", replies={}, mods=set(), java=None)
    monkeypatch.setattr(core.Server, "state", lambda self, sessions=None: w.state)
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: w.state in ("running", "starting"))
    monkeypatch.setattr(core.Server, "has_mod", lambda self, prefix: prefix in w.mods)
    monkeypatch.setattr(core.Server, "java_pid", lambda self: w.java)

    def run(self, command, wait=1.5, timeout=None):
        reply = w.replies.get(command)
        if isinstance(reply, Exception):
            raise reply
        return reply or ""

    monkeypatch.setattr(core.Server, "run", run)
    monkeypatch.setattr(moddoctor, "check", lambda srv, *a, **k: [])
    # the memory state of the Mac running the tests must not decide a verdict
    monkeypatch.setattr(health.psutil, "swap_memory", lambda: SimpleNamespace(total=0, percent=0.0))
    monkeypatch.setattr(platform, "memory_pressure_free_percent", lambda: None)
    return w


def level(items, group):
    return [i.level for i in items if i.group == group]


# ---------- reading the tick time ----------
def test_tick_query_is_read():
    mspt, tps = health.parse_tick_query(TICK)
    assert mspt == 12.5 and tps == 20.0
    assert health.parse_tick_query("Unknown or incomplete command") is None
    assert health.parse_tick_query("Average time per tick: 100.0ms")[1] == 10.0


def test_spark_gives_the_one_minute_value():
    assert health.parse_spark(SPARK) == 14.2
    assert health.parse_spark("TPS from last 5s, 10s, 1m:\n 20.0") == 20.0
    assert health.parse_spark("nothing useful") is None


def test_cant_keep_up_lines_are_counted_inside_the_window_only():
    log = "\n".join(["[12:00:05] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 2500ms or 50 ticks behind",
                     "[12:03:00] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 4100ms or 82 ticks behind",
                     "[11:30:00] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 9000ms or 180 ticks behind",
                     "[12:04:00] [Server thread/INFO]: Steve joined the game"])
    assert health.behind_events(log, at(12, 5)) == (2, 4100)               # the 11:30 one is too old
    assert health.behind_events(log, at(13, 30)) == (0, 0)


def test_the_window_works_round_midnight():
    log = "[23:58:00] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 3000ms or 60 ticks behind"
    assert health.behind_events(log, at(0, 2)) == (1, 3000)


def test_tick_query_decides_first(box):
    box.replies["tick query"] = TICK
    items = health.tick_items(box.server)
    assert level(items, "Speed") == [health.OK] and "20.0 TPS" in items[0].message


def test_slow_ticks_turn_yellow_then_red(box):
    box.replies["tick query"] = "Average time per tick: 55.0ms"             # 18.2 TPS
    assert level(health.tick_items(box.server), "Speed") == [health.WARN]
    box.replies["tick query"] = "Average time per tick: 80.0ms"             # 12.5 TPS
    items = health.tick_items(box.server)
    assert level(items, "Speed") == [health.BAD] and "mc tune" in items[0].fix


def test_spark_is_used_when_tick_query_gives_nothing(box):
    box.mods.add("spark")
    box.replies["tick query"] = "Unknown or incomplete command"
    box.replies["spark tps"] = SPARK
    items = health.tick_items(box.server)
    assert level(items, "Speed") == [health.BAD] and "spark" in items[0].message


def test_the_log_is_the_last_resort(box):
    box.replies["tick query"] = Fail("no answer")
    box.server.log_path.parent.mkdir(parents=True)
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(now))
    box.server.log_path.write_text("".join(f"[{stamp}] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 2200ms or 44 ticks behind\n"
                                           for _ in range(6)))
    items = health.tick_items(box.server, now)
    assert level(items, "Speed") == [health.BAD] and "6 time(s)" in items[0].message
    box.server.log_path.write_text("")
    assert level(health.tick_items(box.server, now), "Speed") == [health.NOTE]       # nothing known: said, not guessed


# ---------- the other groups ----------
def make_backup(s, age_hours, ok=True):
    s.backups_dir.mkdir(parents=True, exist_ok=True)
    p = s.backups_dir / f"world-{age_hours}.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("world/level.dat", "x")
    when = time.time() - age_hours * 3600
    os.utime(p, (when, when))
    if ok:
        backups.verify(p)
        os.utime(p, (when, when))
    return p


def test_a_missing_backup_is_a_warning(box):
    items = health.upkeep_items(box.server)
    assert level(items, "Upkeep") == [health.WARN] and "backup" in items[0].fix


def test_backup_age_is_judged_against_the_schedule(box):
    s = box.server
    s.update(schedules={"backup_every": 6 * 3600})
    make_backup(s, 5)
    assert level(health.upkeep_items(s), "Upkeep") == [health.OK]
    make_backup(s, 14)
    # (the newest is still the 5-hour one)
    for p in s.backups_dir.glob("*5.zip"):
        p.unlink()
    assert level(health.upkeep_items(s), "Upkeep") == [health.WARN]          # 14 h > twice the 6 h schedule


def test_with_no_schedule_a_week_is_the_limit(box):
    s = box.server
    make_backup(s, 24 * 3)
    assert level(health.upkeep_items(s), "Upkeep") == [health.OK]
    for p in s.backups_dir.glob("*.zip"):
        p.unlink()
    make_backup(s, 24 * 9)
    items = health.upkeep_items(s)
    assert level(items, "Upkeep") == [health.WARN] and "no schedule" in items[0].message


def test_a_backup_that_failed_its_check_is_red(box, monkeypatch):
    s = box.server
    make_backup(s, 1)
    monkeypatch.setattr(backups, "status", lambda p: "corrupt")
    assert level(health.upkeep_items(s), "Upkeep") == [health.BAD]


def test_mod_problems_are_a_warning_with_the_way_to_fix_them(box, monkeypatch):
    s = box.server
    make_backup(s, 1)
    monkeypatch.setattr(moddoctor, "check", lambda srv, *a, **k: [SimpleNamespace(level="error", message="Needy needs lib")])
    items = health.upkeep_items(s)
    assert level(items, "Upkeep") == [health.OK, health.WARN] and "mc fix all" in items[1].fix


def test_crashes_in_the_last_day_count(box):
    s = box.server
    assert level(health.stability_items(s), "Stability") == [health.OK]
    events.add("main", "crash", "OutOfMemoryError", when=time.time() - 3600)
    events.add("main", "crash", "old one", when=time.time() - 3 * 86400)
    items = health.stability_items(s)
    assert level(items, "Stability") == [health.WARN] and "1 crash" in items[0].message
    for i in range(2):
        events.add("main", "crash", f"again {i}", when=time.time() - 60)
    assert level(health.stability_items(s), "Stability") == [health.BAD]


def test_offline_mode_without_a_login_mod_is_red(box):
    s = box.server
    s.set_prop("online-mode", "false")
    items = health.security_items(s)
    assert health.BAD in level(items, "Security") and "easyauth" in " ".join(i.fix for i in items)
    box.mods.add("easyauth")
    assert health.BAD not in level(health.security_items(s), "Security")


def test_a_weak_console_password_is_red(box):
    s = box.server
    s.set_prop("enable-rcon", "true")
    s.set_prop("rcon.password", "short")
    assert health.BAD in level(health.security_items(s), "Security")
    s.set_prop("rcon.password", "x" * 30)
    assert health.BAD not in level(health.security_items(s), "Security")


def test_low_disk_is_red(box, monkeypatch):
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: SimpleNamespace(free=2 * 2**30, total=100 * 2**30, used=98 * 2**30))
    assert level(health.storage_items(box.server), "Storage")[0] == health.BAD
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: SimpleNamespace(free=200 * 2**30, total=500 * 2**30, used=300 * 2**30))
    assert level(health.storage_items(box.server), "Storage")[0] == health.OK


# ---------- the whole report ----------
def test_verdict_counts_warnings_and_problems():
    ok, warn, bad = (health.Item("g", lv, "m") for lv in (health.OK, health.WARN, health.BAD))
    assert health.verdict([ok, health.Item("g", health.NOTE, "n")]) == ("healthy", health.OK)
    assert health.verdict([ok, warn, warn]) == ("needs attention (2)", health.WARN)
    assert health.verdict([ok, warn, bad]) == ("problem (2)", health.BAD)


def test_a_stopped_server_is_reported_not_guessed_about(box):
    box.state = "stopped"
    items = health.report(box.server)
    assert items[0].group == "Speed" and items[0].level == health.NOTE and "stopped" in items[0].message


def test_a_crashed_server_is_red(box):
    box.state = "crashed"
    assert health.report(box.server)[0].level == health.BAD


def test_one_failing_check_is_a_line_not_a_crash(box, monkeypatch):
    def broken(s, *a):
        raise RuntimeError("odd")

    monkeypatch.setattr(health, "security_items", broken)
    box.replies["tick query"] = TICK
    items = health.report(box.server)
    assert any(i.message.startswith("couldn't be checked: RuntimeError") for i in items)


def test_lines_are_plain_ascii_with_the_fix_under_the_item(box):
    box.replies["tick query"] = "Average time per tick: 80.0ms"
    rows = health.lines(health.tick_items(box.server))
    text = "\n".join(t for _, t in rows)
    text.encode("ascii")
    assert "[x] 12.5 TPS" in text and "      -> " in text


def test_the_command_exits_1_on_a_red_item(box):
    box.replies["tick query"] = "Average time per tick: 80.0ms"
    r = CliRunner().invoke(app, ["-s", "main", "health"])
    assert r.exit_code == 1 and "Verdict: problem" in r.output
    box.replies["tick query"] = TICK
    make_backup(box.server, 1)
    box.server.set_prop("white-list", "true")
    r = CliRunner().invoke(app, ["-s", "main", "health"])
    assert r.exit_code == 0 and "Verdict: healthy" in r.output


def test_doctor_ends_with_the_verdict(box, monkeypatch):
    from mcctl import network
    monkeypatch.setattr(network, "doctor", lambda tgt, auth=True: [network.Check("Network", True, "fine")])
    box.replies["tick query"] = TICK
    r = CliRunner().invoke(app, ["-s", "main", "doctor"])
    assert "Health of 'main':" in r.output


# ---------- mc sysinfo ----------
def test_sysinfo_never_shows_the_wifi_address_in_hidden_mode(box, monkeypatch):
    monkeypatch.setattr(platform, "lan_ip", lambda: "192.168.1.77")
    core.save_setting("share_mode", "hidden")
    text = "\n".join(health.sysinfo_lines([box.server]))
    assert "192.168.1.77" not in text and "Server main" in text
    assert "192.168.1.77" in "\n".join(health.sysinfo_lines([box.server], show_ip=True))


def test_sysinfo_command_lists_the_servers(box):
    r = CliRunner().invoke(app, ["sysinfo"])
    assert r.exit_code == 0 and "CPU:" in r.output and "Server main" in r.output


def test_the_support_bundle_has_the_system_section(box, monkeypatch):
    from mcctl import network
    monkeypatch.setattr(network, "doctor", lambda servers, **kw: [])
    text = support.bundle()
    assert "== System ==" in text and "CPU:" in text
