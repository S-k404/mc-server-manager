"""Tests for `mc vpn stop [all]` and agent change logging."""
from mcctl import agent, events, vpn


def test_vpn_stop_reports_and_removes(monkeypatch):
    removed = []
    monkeypatch.setattr(vpn.dk, "available", lambda: True)
    monkeypatch.setattr(vpn.dk, "state", lambda name: "running" if name == vpn.VPN else "missing")
    monkeypatch.setattr(vpn.dk, "remove", lambda name: removed.append(name))

    messages = []
    monkeypatch.setattr(vpn, "ok", lambda msg: messages.append(("ok", msg)))
    monkeypatch.setattr(vpn, "info", lambda msg: messages.append(("info", msg)))

    vpn.stop(stop_all=False)
    assert vpn.VPN in removed
    assert any("Stopped and removed Docker container" in m[1] for m in messages)
    assert any("VPN stopped" in m[1] for m in messages)


def test_vpn_stop_all_stops_worlds_and_containers(monkeypatch):
    stopped_servers = []

    class FakeServer:
        def __init__(self, name, is_up=True):
            self.name = name
            self._up = is_up

        def up(self):
            return self._up

        def owner(self, sessions=None):
            return "mc" if self._up else None

    fake_s1 = FakeServer("main", is_up=True)
    fake_s2 = FakeServer("lobby", is_up=False)

    monkeypatch.setattr(vpn, "all_servers", lambda: [fake_s1, fake_s2])

    from mcctl import servers
    monkeypatch.setattr(servers, "stop", lambda s: stopped_servers.append(s.name))

    removed_containers = []
    monkeypatch.setattr(vpn.dk, "available", lambda: True)
    monkeypatch.setattr(vpn.dk, "state", lambda name: "running" if name in (vpn.VPN, vpn.FORWARD) else "missing")
    monkeypatch.setattr(vpn.dk, "remove", lambda name: removed_containers.append(name))

    messages = []
    monkeypatch.setattr(vpn, "ok", lambda msg: messages.append(("ok", msg)))
    monkeypatch.setattr(vpn, "info", lambda msg: messages.append(("info", msg)))

    vpn.stop(stop_all=True)
    assert stopped_servers == ["main"]
    assert set(removed_containers) == {vpn.VPN, vpn.FORWARD}
    assert any("Stopped 1 world(s): main" in m[1] for m in messages)


def test_vpn_stop_all_handles_docker_down_gracefully(monkeypatch):
    stopped_servers = []

    class FakeServer:
        def __init__(self, name):
            self.name = name

        def up(self):
            return True

        def owner(self, sessions=None):
            return "mc"

    fake_s = FakeServer("world1")
    monkeypatch.setattr(vpn, "all_servers", lambda: [fake_s])

    from mcctl import servers
    monkeypatch.setattr(servers, "stop", lambda s: stopped_servers.append(s.name))

    monkeypatch.setattr(vpn.dk, "available", lambda: False)

    warnings = []
    monkeypatch.setattr(vpn, "warn", lambda msg: warnings.append(msg))
    monkeypatch.setattr(vpn, "ok", lambda msg: None)

    vpn.stop(stop_all=True)
    assert stopped_servers == ["world1"]
    assert any("Docker is not running" in w for w in warnings)


def test_agent_log_change_records_action_and_reason(tmp_path, monkeypatch):
    changes_log = tmp_path / "agent-changes.log"
    agent_log = tmp_path / "agent.log"
    monkeypatch.setattr(agent, "CHANGES_LOG", changes_log)
    monkeypatch.setattr(agent, "LOG_FILE", agent_log)

    events_recorded = []
    monkeypatch.setattr(events, "add", lambda srv, kind, text: events_recorded.append((srv, kind, text)))

    agent.log_change("Restarted server", "Server crashed with exit code 1", "survival")

    assert changes_log.exists()
    content = changes_log.read_text()
    assert "'survival': Restarted server" in content
    assert "reason: Server crashed with exit code 1" in content

    assert len(events_recorded) == 1
    assert events_recorded[0][0] == "survival"
    assert events_recorded[0][1] == "agent_change"
