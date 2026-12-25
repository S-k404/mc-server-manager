"""Tests for Group A dashboard additions:
1. Mods tab: switch off/on, undo, add preset, disabled mods visible.
2. Players tab: ban IP, blocklist modal, access mode dropdown.
3. Health: standing line on Overview, section on Resources.
4. Game tab: admin actions section, parameterless actions in palette.
5. Files tab: singleplayer/Prism saves picker.
6. First run: opens New-server dialog once when no servers exist.
"""
import asyncio
from pathlib import Path

from textual.widgets import Button, Input, Select, Static

from mcctl import health, moderation, mods, share, worlds
from mcctl.tui import app as tui
from mcctl.tui.modals import BlocklistModal, Confirm, NewServer, SingleplayerPicker
from mcctl.tui.widgets import CopyTable
from tests.test_tui import ready


def run(coro):
    return asyncio.run(coro)


def test_mods_tab_shows_disabled_mods_and_toggle_and_undo(make_server, monkeypatch):
    s = make_server("pytest-mods-ui", loader="fabric")
    s.mods_dir.mkdir(parents=True, exist_ok=True)
    (s.mods_dir / "foo.jar").write_text("fake jar")
    (s.mods_dir / "bar.jar.disabled").write_text("disabled fake jar")

    toggled = []
    rolled_back = []
    installed_presets = []
    monkeypatch.setattr(mods, "disable", lambda srv, name: toggled.append(("disable", name)))
    monkeypatch.setattr(mods, "enable", lambda srv, name: toggled.append(("enable", name)))
    monkeypatch.setattr(mods, "rollback", lambda srv: rolled_back.append(srv.name))
    monkeypatch.setattr(mods, "add_preset", lambda srv, name: installed_presets.append(name))
    monkeypatch.setattr(mods, "snapshots", lambda srv: [Path("/fake/snap")])
    monkeypatch.setattr(mods, "sync", lambda srv: ({}, ["foo.jar"]))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("mods")
            await pilot.pause(0.5)

            table = app.query_one("#mods-table", CopyTable)
            keys = [k.value for k in table.rows.keys()]
            assert any("disabled:bar.jar.disabled" in str(k) for k in keys)

            # Test undo button
            app.query_one("#mods-undo", Button).press()
            await pilot.pause(0.5)

            # Test preset install
            preset_sel = app.query_one("#mods-preset", Select)
            preset_sel.value = "admin"
            app.query_one("#mods-preset-add", Button).press()
            await pilot.pause(0.5)

            # Test toggle on disabled mod
            app.pane("mods").selected = lambda _: "disabled:bar.jar.disabled"
            app.query_one("#mods-toggle", Button).press()
            await pilot.pause(0.5)

            # Test toggle on enabled mod
            app.pane("mods").selected = lambda _: "foo.jar"
            app.query_one("#mods-toggle", Button).press()
            await pilot.pause(0.5)

    run(go())
    assert rolled_back == [s.name]
    assert installed_presets == ["admin"]
    assert ("enable", "bar.jar.disabled") in toggled
    assert ("disable", "foo.jar") in toggled


def test_players_tab_access_mode_ban_ip_and_blocklist(make_server, monkeypatch):
    s = make_server("pytest-players-ui")
    access_set = []
    banned_ips = []
    warned = []
    monkeypatch.setattr(moderation, "set_access", lambda srv, mode: access_set.append((srv.name, mode)))
    monkeypatch.setattr(moderation, "ban_ip", lambda srv, name, reason="": banned_ips.append((name, reason)))

    async def go():
        app = tui.Dashboard(target=s.name)
        monkeypatch.setattr(app, "notify", lambda msg, **kw: warned.append(msg))
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("players")
            await pilot.pause(0.5)

            # 1. Access mode
            app.query_one("#pl-access", Select).value = "maintenance"
            app.query_one("#pl-access-set", Button).press()
            await pilot.pause(0.5)

            # 2. Blocklist modal
            app.query_one("#pl-blocklist", Button).press()
            await pilot.pause(0.5)
            assert isinstance(app.screen, BlocklistModal)
            app.screen.action_close()
            await pilot.pause(0.5)

            # 3. Ban IP in hidden mode -> refused
            monkeypatch.setattr(share, "mode", lambda: "hidden")
            app.query_one("#pl-name", Input).value = "Steve"
            app.query_one("#pl-ban-ip", Button).press()
            await pilot.pause(0.4)
            assert any("hidden mode" in str(w) for w in warned)

            # 4. Ban IP in local mode -> confirmed & executed
            monkeypatch.setattr(share, "mode", lambda: "local")
            app.query_one("#pl-ban-ip", Button).press()
            await pilot.pause(0.4)
            assert isinstance(app.screen, Confirm)
            await pilot.click("#yes")
            await pilot.pause(0.5)

    run(go())
    assert access_set == [(s.name, "maintenance")]
    assert any(b[0] == "Steve" for b in banned_ips)


def test_blocklist_modal_add_and_remove(make_server):
    s = make_server("pytest-blocklist-modal")
    moderation.block_add(s, "^bot_.*")

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            modal = BlocklistModal(s)
            app.push_screen(modal)
            await pilot.pause(0.5)

            # Check pattern is listed
            t = modal.query_one("#bl-table", CopyTable)
            assert t.row_count == 1

            # Add another pattern
            modal.query_one("#bl-pattern", Input).value = "^spammer_.*"
            modal.query_one("#bl-add", Button).press()
            await pilot.pause(0.3)
            assert t.row_count == 2
            assert "^spammer_.*" in moderation.blocklist(s)

            # Remove first pattern
            t.move_cursor(row=0)
            modal.query_one("#bl-remove", Button).press()
            await pilot.pause(0.3)
            assert t.row_count == 1
            assert "^bot_.*" not in moderation.blocklist(s)

            modal.action_close()
            await pilot.pause(0.3)

    run(go())


def test_health_standing_line_and_resources_section(make_server, monkeypatch):
    s = make_server("pytest-health-ui")
    monkeypatch.setattr(health, "report", lambda srv, **kw: [
        health.Item("Speed", health.OK, "speed is fine"),
        health.Item("Stability", health.WARN, "lag detected", fix="mc fix")
    ])

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            # Overview has standing health line
            app.action_tab("overview")
            await pilot.pause(0.8)
            health_text = str(app.query_one("#ov-health", Static).content)
            assert "Health:" in health_text and "needs attention" in health_text

            # Resources has health section
            app.action_tab("resources")
            await pilot.pause(0.8)
            res_health = str(app.query_one("#res-health-body", Static).content)
            assert "Verdict:" in res_health and "needs attention" in res_health
            assert "lag detected" in res_health

    run(go())


def test_game_tab_admin_actions_and_palette(make_server, monkeypatch):
    s = make_server("pytest-game-actions")
    actions_run = []
    from mcctl import game
    monkeypatch.setattr(game, "set_time", lambda srv, val: actions_run.append("day"))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("game")
            await pilot.pause(0.5)

            # Check that button exists for parameterless action
            day_btn = app.query_one("#gm-act-day", Button)
            assert day_btn is not None
            day_btn.press()
            await pilot.pause(0.5)

            # Check system commands in palette include admin actions
            cmds = list(app.get_system_commands(app.screen))
            admin_cmds = [c for c in cmds if str(c.title).startswith("Admin:")]
            assert len(admin_cmds) >= 8
            assert any("Make it day" in str(c.title) for c in admin_cmds)

    run(go())
    assert "day" in actions_run


def test_files_tab_singleplayer_picker(make_server, monkeypatch, tmp_path):
    s = make_server("pytest-files-sp")
    fake_save_dir = tmp_path / "MySave"
    fake_save_dir.mkdir()
    fake_save = worlds.Save(fake_save_dir, "MySave", "1.21", 1728000000, "Prism: test")
    monkeypatch.setattr(worlds, "singleplayer_saves", lambda: [fake_save])

    imported = []
    from mcctl import backups
    monkeypatch.setattr(backups, "world_import", lambda srv, path: imported.append((srv.name, path)))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(180, 55)) as pilot:
            await ready(app, pilot)
            app.action_tab("files")
            await pilot.pause(0.5)

            app.query_one("#fl-import-sp", Button).press()
            await pilot.pause(0.5)
            assert isinstance(app.screen, SingleplayerPicker)

            # Choose the first row
            await pilot.click("#choose")
            await pilot.pause(0.4)
            assert isinstance(app.screen, Confirm)
            await pilot.click("#yes")
            await pilot.pause(0.5)

    run(go())
    assert imported == [(s.name, str(fake_save_dir))]


def test_first_run_with_no_servers_opens_new_server(monkeypatch):
    from mcctl import core
    monkeypatch.setattr(core, "all_servers", lambda: [])
    monkeypatch.setattr(tui, "all_servers", lambda: [])
    saved_settings = {}
    monkeypatch.setattr(core, "save_setting", lambda k, v: saved_settings.update({k: v}))
    monkeypatch.setattr(tui, "save_setting", lambda k, v: saved_settings.update({k: v}))
    monkeypatch.setattr(core, "setting", lambda k, default=None: saved_settings.get(k, default))
    monkeypatch.setattr(tui, "setting", lambda k, default=None: saved_settings.get(k, default))

    async def go():
        app = tui.Dashboard(first_run=True)
        async with app.run_test(size=(180, 55)) as pilot:
            for _ in range(50):
                await pilot.pause(0.1)
                if isinstance(app.screen, NewServer):
                    break
            assert isinstance(app.screen, NewServer)

    run(go())
    assert saved_settings.get("first_run_new_server_shown") is True
