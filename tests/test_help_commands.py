"""Tests for `mc help`, `mc commands`, `mc list-commands`, and command completion."""
from typer.testing import CliRunner

from mcctl import cli
from mcctl.cli import app


def test_mc_help_shows_root_panels():
    r = CliRunner().invoke(app, ["help"])
    assert r.exit_code == 0
    for title in ("Server", "Players", "Health", "Help & Commands"):
        assert title in r.output
    assert "Tip:" in r.output


def test_mc_help_specific_command():
    r = CliRunner().invoke(app, ["help", "backup"])
    assert r.exit_code == 0
    assert "World backups" in r.output
    assert "restore" in r.output
    assert "verify" in r.output


def test_mc_help_nested_subcommand():
    r = CliRunner().invoke(app, ["help", "backup", "restore"])
    assert r.exit_code == 0
    assert "Restore a backup" in r.output


def test_mc_help_unknown_command_suggests_match():
    r = CliRunner().invoke(app, ["help", "backpu"])
    assert r.exit_code != 0
    assert "Unknown command: 'backpu'" in r.output
    assert "backup" in r.output


def test_mc_commands_overview():
    r = CliRunner().invoke(app, ["commands"])
    assert r.exit_code == 0
    assert "Help & Commands" in r.output
    assert "Tip: Run 'mc commands --all'" in r.output


def test_mc_commands_all():
    r = CliRunner().invoke(app, ["commands", "--all"])
    assert r.exit_code == 0
    assert "mc backup restore" in r.output
    assert "mc access" in r.output
    assert "mc agent reload" in r.output


def test_mc_commands_specific():
    r = CliRunner().invoke(app, ["commands", "start"])
    assert r.exit_code == 0
    assert "Start the server" in r.output


def test_mc_list_commands_alias():
    r = CliRunner().invoke(app, ["list-commands"])
    assert r.exit_code == 0
    assert "Help & Commands" in r.output


def test_mc_list_of_commands_phrase():
    r = CliRunner().invoke(app, ["list", "of", "commands"])
    assert r.exit_code == 0
    assert "Help & Commands" in r.output


def test_mc_list_alias():
    r = CliRunner().invoke(app, ["list"])
    assert r.exit_code == 0
    assert "Help & Commands" in r.output


def test_mc_list_servers():
    r = CliRunner().invoke(app, ["list", "servers"])
    assert r.exit_code == 0


def test_complete_commands():
    res = cli.complete_commands("ba")
    assert "backup" in res
    assert "ban" in res
    assert "docs" not in res  # hidden command not completed
