"""Dashboard: a ban can have a length, the ban list shows what is left, the Health check dialog holds the health report."""
import asyncio

from textual.widgets import Button, Input

from mcctl import health, moderation, network, players
from mcctl.tui import app as tui
from mcctl.tui.modals import Confirm, TextResult
from tests.test_tui import ready


def run(coro):
    return asyncio.run(coro)


def test_ban_length_field_is_on_the_players_tab_and_reaches_the_ban(make_server, monkeypatch):
    s = make_server("pytest-ban")
    seen = []
    monkeypatch.setattr(players, "ban", lambda srv, name, reason="", duration=None: seen.append((name, reason, duration)))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("players")
            await pilot.pause(0.5)
            app.query_one("#pl-name", Input).value = "Griefer"
            app.query_one("#pl-reason", Input).value = "spam"
            app.query_one("#pl-length", Input).value = "3d"
            app.query_one("#pl-ban", Button).press()
            await pilot.pause(0.4)
            assert isinstance(app.screen, Confirm) and "for 3d" in app.screen.question
            await pilot.click("#yes")
            await pilot.pause(0.8)
    run(go())
    assert seen == [("Griefer", "spam", "3d")]


def test_a_ban_without_a_length_is_for_good_and_a_bad_length_is_refused(make_server, monkeypatch):
    s = make_server("pytest-ban2")
    seen, warned = [], []
    monkeypatch.setattr(players, "ban", lambda srv, name, reason="", duration=None: seen.append(duration))

    async def go():
        app = tui.Dashboard(target=s.name)
        monkeypatch.setattr(app, "notify", lambda msg, **kw: warned.append(msg))
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("players")
            await pilot.pause(0.5)
            app.query_one("#pl-name", Input).value = "Griefer"
            app.query_one("#pl-length", Input).value = "soon"
            app.query_one("#pl-ban", Button).press()
            await pilot.pause(0.4)
            assert not isinstance(app.screen, Confirm) and any("Ban length" in w for w in warned)
            app.query_one("#pl-length", Input).value = ""
            app.query_one("#pl-ban", Button).press()
            await pilot.pause(0.4)
            await pilot.click("#yes")
            await pilot.pause(0.8)
    run(go())
    assert seen == [None]


def test_the_ban_list_dialog_shows_time_left_and_addresses(make_server, monkeypatch):
    s = make_server("pytest-ban3", props={"online-mode": "false"})
    moderation.ban(s, "Griefer", "3d", "spam")
    moderation.ban_ip(s, "203.0.113.7", "bots")

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("players")
            await pilot.pause(0.5)
            app.query_one("#pl-bans", Button).press()
            for _ in range(30):
                await pilot.pause(0.1)
                if isinstance(app.screen, TextResult):
                    break
            assert isinstance(app.screen, TextResult)
            return app.screen.body
    text = run(go())
    assert "Griefer" in text and "3 days left" in text and "spam" in text
    assert "203.0.113.7" in text and "address" in text and "bots" in text


def test_the_health_check_dialog_adds_the_health_report(make_server, monkeypatch):
    s = make_server("pytest-hc")
    monkeypatch.setattr(network, "doctor", lambda servers, **kw: [network.Check("Network", True, "fine")])
    monkeypatch.setattr(health, "report", lambda srv, **kw: [health.Item("Upkeep", health.WARN, "There is no backup of this world [x]", "mc backup")])

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_doctor()
            for _ in range(30):
                await pilot.pause(0.1)
                if isinstance(app.screen, TextResult):
                    break
            assert isinstance(app.screen, TextResult)
            return app.screen.body
    body = run(go())
    assert "Network" in body and "fine" in body                                  # the old checks are still there
    assert "Health of 'pytest-hc':[/] [yellow]needs attention (1)[/]" in body    # ... and the verdict of the report
    assert "There is no backup of this world \\[x]" in body                      # a [x] inside a message stays text, it is not a markup tag
    assert "-> mc backup" in body
