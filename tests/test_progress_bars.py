"""Tests for progress bars and status updates across mc commands."""
from mcctl import core, repair, vpn
from rich.console import Console


def test_core_batch_reporter_delegation():
    calls = []

    class MockReporter(core.Reporter):
        def batch_start(self, desc, total, status=""):
            calls.append(("start", desc, total, status))
            return "active"

        def batch_update(self, completed=None, advance=None, total=None, status=None):
            calls.append(("update", completed, advance, total, status))

        def batch_print(self, msg):
            calls.append(("print", msg))

        def batch_finish(self, status="Done"):
            calls.append(("finish", status))

    orig = core._reporter
    try:
        mock = MockReporter()
        core.set_reporter(mock)
        res = core.batch_start("Test Task", 5, "Starting...")
        assert res == "active"
        core.batch_update(completed=2, status="In progress...")
        core.batch_print("Middle log")
        core.batch_finish(status="Completed")

        assert calls == [
            ("start", "Test Task", 5, "Starting..."),
            ("update", 2, None, None, "In progress..."),
            ("print", "Middle log"),
            ("finish", "Completed"),
        ]
    finally:
        core.set_reporter(orig)


def test_wait_healthy_calls_on_tick(monkeypatch):
    ticks = []

    def fake_health(name):
        if len(ticks) >= 2:
            return "healthy"
        return "unhealthy"

    monkeypatch.setattr(vpn.dk, "health", fake_health)
    monkeypatch.setattr(vpn.dk, "state", lambda name: "running")
    monkeypatch.setattr(vpn.time, "sleep", lambda s: None)

    ok = vpn._wait_healthy(vpn.VPN, seconds=10, on_tick=lambda el, lim: ticks.append((el, lim)))
    assert ok is True
    assert len(ticks) == 2
    assert ticks[0] == (1, 10)
    assert ticks[1] == (2, 10)


def test_report_address_calls_on_tick(monkeypatch):
    ticks = []

    def fake_port():
        if len(ticks) >= 3:
            return 54321
        return None

    monkeypatch.setattr(vpn, "forwarded_port", fake_port)
    monkeypatch.setattr(vpn, "_start_dependents", lambda forwarded=None: None)
    monkeypatch.setattr(vpn, "status", lambda: {"public": "198.51.100.1:54321"})
    monkeypatch.setattr(vpn, "server_down_note", lambda: None)
    monkeypatch.setattr(vpn, "ok", lambda msg: None)
    monkeypatch.setattr(vpn.time, "sleep", lambda s: None)

    vpn._report_address(on_tick=lambda el, lim: ticks.append((el, lim)))
    assert len(ticks) == 3
    assert ticks[0] == (1, 30)
    assert ticks[1] == (2, 30)
    assert ticks[2] == (3, 30)


def test_vpn_trace_notifies_on_step(monkeypatch):
    steps_seen = []
    monkeypatch.setattr(vpn.dk, "available", lambda: True)
    monkeypatch.setattr(vpn, "configured", lambda: True)
    monkeypatch.setattr(vpn.dk, "state", lambda name: "stopped")

    vpn.trace(on_step=lambda msg: steps_seen.append(msg))
    assert "Docker answers" in steps_seen
    assert "VPN key saved" in steps_seen
    assert "VPN container running" in steps_seen


def test_vpn_fix_passes_on_step(monkeypatch):
    steps_seen = []
    fake_step = vpn.Step(True, "Docker answers", "", "")
    monkeypatch.setattr(vpn, "trace", lambda on_step=None: [
        on_step("Tracing hop...") if on_step else None,
        fake_step
    ][1:])

    vpn.fix(on_step=lambda msg: steps_seen.append(msg))
    assert "Tracing hop..." in steps_seen


def test_repair_run_notifies_on_step(monkeypatch):
    steps_seen = []
    class FakeServer:
        name = "main"
        docker = False
        inst = type("Inst", (), {"desired": "stopped"})()
        loader_info = type("Loader", (), {"content": ""})()
        def state(self): return "stopped"
        def up(self): return False
        def owner(self, sessions=None): return None

    monkeypatch.setattr(repair, "all_servers", lambda: [FakeServer()])
    monkeypatch.setattr(repair.vpn, "enabled", lambda: False)
    monkeypatch.setattr(repair.share, "bonjour_ensure", lambda: "")
    monkeypatch.setattr(repair.share, "mode", lambda: "local")
    monkeypatch.setattr(repair.voice, "servers_using_voice", lambda: [])

    repair.run(start_servers=False, say=lambda m: None, on_step=lambda s: steps_seen.append(s))
    assert any("Docker" in s for s in steps_seen)
    assert any("server states" in s.lower() for s in steps_seen)
    assert any("share mode" in s.lower() for s in steps_seen)


def test_rich_reporter_batch_lifecycle(monkeypatch):
    from mcctl.cli import RichReporter
    import mcctl.cli as cli

    test_console = Console(force_terminal=True, color_system=None, width=80)
    monkeypatch.setattr(cli, "console", test_console)

    reporter = RichReporter()
    prog = reporter.batch_start("Building Stack", total=3, status="Step 1...")
    assert prog is not None
    assert reporter._batch is True

    reporter.batch_update(completed=1, status="Step 2...")
    reporter.batch_print("Step 2 log message")
    reporter.progress("Doing work...")
    reporter.batch_finish(status="Finished")

    assert reporter._batch is False
    assert reporter._progress is None


def test_cli_commands_with_spinners_and_batch(monkeypatch):
    from typer.testing import CliRunner
    from mcctl.cli import app
    from mcctl import llm, network, voice

    llm_actions = []
    monkeypatch.setattr(llm, "start", lambda: llm_actions.append("start"))
    monkeypatch.setattr(llm, "stop", lambda: llm_actions.append("stop"))

    runner = CliRunner()
    res_start = runner.invoke(app, ["llm", "start"])
    assert res_start.exit_code == 0
    assert "start" in llm_actions

    res_stop = runner.invoke(app, ["llm", "stop"])
    assert res_stop.exit_code == 0
    assert "stop" in llm_actions

    auth_called = []
    class FakeAuthCheck:
        group = "Direct connection"
        good = True
        message = "session.minecraft.net reachable"
        fix = ""

    monkeypatch.setattr(network, "auth_checks", lambda: auth_called.append(True) or [FakeAuthCheck()])
    res_auth = runner.invoke(app, ["net", "auth"])
    assert res_auth.exit_code == 0
    assert len(auth_called) == 1
    assert "session.minecraft.net" in res_auth.output

    voice_called = []
    monkeypatch.setattr(voice, "servers_using_voice", lambda: voice_called.append(True) or [])
    res_voice = runner.invoke(app, ["vpn", "voice"])
    assert res_voice.exit_code == 0
    assert len(voice_called) == 1
    assert "No server has Simple Voice Chat installed" in res_voice.output


def test_additional_cli_commands_with_spinners(monkeypatch):
    from typer.testing import CliRunner
    from mcctl.cli import app
    from mcctl import datapacks, modnotes, mods, support

    class DummyServer:
        name = "test"
        version = "1.21"
        dir = None
        label = "Fabric"
        inst = type("Inst", (), {"backup_push_to": None})()
        def up(self): return True

    dummy = DummyServer()
    import mcctl.cli as cli
    monkeypatch.setattr(cli, "one", lambda: dummy)

    # Test datapack search
    dp_searched = []
    monkeypatch.setattr(datapacks, "search", lambda s, q: dp_searched.append(q) or [{"slug": "gravestones", "title": "Gravestones", "downloads": 100, "description": "desc"}])
    runner = CliRunner()
    res = runner.invoke(app, ["datapack", "search", "grave"])
    assert res.exit_code == 0
    assert dp_searched == ["grave"]

    # Test modnotes explain
    explained = []
    monkeypatch.setattr(modnotes, "explain", lambda s, name: explained.append(name) or ["It adds graves."])
    res_exp = runner.invoke(app, ["mods", "explain", "gravestones"])
    assert res_exp.exit_code == 0
    assert explained == ["gravestones"]

    # Test support bundle
    bundled = []
    monkeypatch.setattr(support, "bundle", lambda lines: bundled.append(lines) or "SUPPORT DUMP")
    res_sup = runner.invoke(app, ["support"])
    assert res_sup.exit_code == 0
    assert len(bundled) == 1
    assert "SUPPORT DUMP" in res_sup.output
