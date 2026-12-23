"""Navigation: help panels for every command, tab completion that cannot fail, pickers only where somebody can answer."""
import json
import time

import pytest
import typer.main
from typer.testing import CliRunner

from mcctl import cli, core
from mcctl.cli import app


def root():
    return typer.main.get_command(app)


def test_every_visible_command_is_in_a_help_panel():
    missing = [n for n, c in root().commands.items() if not getattr(c, "hidden", False) and not getattr(c, "rich_help_panel", None)]
    assert missing == []


def test_the_panels_are_the_documented_ones_and_nothing_is_lost_in_misc():
    panels = {c.rich_help_panel for c in root().commands.values() if not getattr(c, "hidden", False)}
    assert panels <= set(cli.HELP_PANELS) | {"Misc"}
    misc = sorted(n for n, c in root().commands.items() if not c.hidden and c.rich_help_panel == "Misc")
    assert misc == ["cat"]                                   # a new command should be given a panel, not left in Misc by accident


def test_the_panel_table_names_only_real_commands():
    real = set(root().commands)
    assert [n for n in cli.PANEL_OF if n not in real] == []


def test_help_shows_the_panels():
    out = CliRunner().invoke(app, ["--help"]).output
    for title in ("Server", "Players", "Worlds & Backups", "Health", "Network & VPN"):
        assert title in out


def test_a_typo_suggests_the_command():
    r = CliRunner().invoke(app, ["strat"])
    assert r.exit_code != 0 and "start" in r.output
    assert "restore" in CliRunner().invoke(app, ["backup", "restor"]).output


# ---------- completion ----------
@pytest.fixture
def box(make_server):
    s = make_server("a")
    (s.dir / "usercache.json").write_text(json.dumps([{"name": "Steve", "uuid": "1"}, {"name": "Alex", "uuid": "2"}]))
    s.backups_dir.mkdir(parents=True)
    (s.backups_dir / "world-20261001-100000.zip").write_bytes(b"zip")
    (s.dir / "mods").mkdir()
    (s.dir / "mods" / "my-own-mod.jar").write_bytes(b"jar")
    return s


def test_players_backups_and_settings_complete(box):
    assert cli.complete_players("st") == ["Steve"] and cli.complete_players("") == ["Alex", "Steve"]
    assert cli.complete_backups("world") == ["world-20261001-100000.zip"]
    assert "view-distance" in cli.complete_settings("view")
    assert cli.complete_settings("zzz-nothing") == []


def test_installed_mods_complete(box, monkeypatch):
    from mcctl import mods
    monkeypatch.setattr(mods, "read_lock", lambda s: ({}, ["my-own-mod.jar"]))
    assert cli.complete_mods("my") == ["my-own-mod"]


def test_remotes_complete(box):
    core.save_setting("remotes", {"vps": {"target": "u@h"}, "home": {"target": "u@h2"}})
    assert cli.complete_remotes("v") == ["vps"]


def test_completion_never_raises_and_is_quick_without_servers_or_files(monkeypatch):
    start = time.monotonic()
    for fn in (cli.complete_players, cli.complete_backups, cli.complete_mods, cli.complete_datapacks, cli.complete_remotes, cli.complete_settings):
        assert isinstance(fn(""), list)                      # no servers exist at all: an empty list, not a traceback
    assert time.monotonic() - start < 1.0
    monkeypatch.setattr(cli, "all_servers", lambda: (_ for _ in ()).throw(OSError("disk gone")))
    assert cli.complete_players("") == []


def test_the_shell_protocol_answers_for_a_player(box, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = {**os.environ, "_MC_COMPLETE": "complete_bash", "COMP_WORDS": "mc ban S", "COMP_CWORD": "2", "MC_HOME": str(core.ROOT)}
    out = subprocess.run([sys.executable, "-m", "mcctl"], env=env, capture_output=True, text=True, cwd=str(Path(cli.__file__).resolve().parent.parent)).stdout
    assert out.split() == ["Steve"]


# ---------- pickers ----------
def test_a_picker_is_never_shown_without_a_terminal(box):
    r = CliRunner().invoke(app, ["-s", "a", "backup", "restore"])                 # CliRunner's stdin is not a terminal
    assert r.exit_code != 0 and "mc backup list" in str(r.exception)


def test_a_picker_on_a_terminal_lists_and_takes_a_number(box, monkeypatch):
    monkeypatch.setattr(cli, "interactive", lambda: True)
    seen = []
    from mcctl import backups
    monkeypatch.setattr(backups, "restore", lambda s, name: seen.append(name))
    monkeypatch.setattr(backups, "describe", lambda s, name: {})
    monkeypatch.setattr(backups, "describe_text", lambda d: "")
    r = CliRunner().invoke(app, ["-s", "a", "backup", "restore", "--yes"], input="1\n")
    assert r.exit_code == 0, r.output
    assert "world-20261001-100000.zip" in r.output and seen == ["world-20261001-100000.zip"]


def test_a_picker_refuses_a_number_outside_the_list(box, monkeypatch):
    monkeypatch.setattr(cli, "interactive", lambda: True)
    r = CliRunner().invoke(app, ["-s", "a", "backup", "restore", "--yes"], input="7\n")
    assert r.exit_code != 0 and "isn't in the list" in str(r.exception)


def test_use_without_a_name_picks_a_server(box, monkeypatch, make_server):
    make_server("b", port=25566)
    monkeypatch.setattr(cli, "interactive", lambda: True)
    r = CliRunner().invoke(app, ["use"], input="2\n")
    assert r.exit_code == 0 and core.setting("default") == "b"


def test_naming_the_thing_still_works_without_any_prompt(box):
    r = CliRunner().invoke(app, ["use", "a"])
    assert r.exit_code == 0 and core.setting("default") == "a"
