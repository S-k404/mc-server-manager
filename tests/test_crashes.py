"""Inputs that used to crash mc, or be read as something they are not: odd mod metadata, brackets in names and messages,
a chat line that closes a markup tag, a password with a line break, a server that answers a ping with one byte."""
import io
import json
import time
import urllib.error
import zipfile
import zlib

import pytest
from typer.testing import CliRunner

from mcctl import atomic, cli, core, events, game, metrics, modconfig, moddoctor, modmeta, mods, players, resourcepack, speedtest, vpn
from mcctl.core import Fail
from mcctl.tui import app as tui
from mcctl.tui.modals import Confirm
from test_moddoctor import put
from test_tui import ready

FORGE = ("META-INF/mods.toml",)
BUKKIT = ("plugin.yml", "paper-plugin.yml")


def make_jar(tmp_path, files, name="m.jar"):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return p


# ===================================================================== mod metadata
def test_a_forge_jar_with_no_mods_entry_is_a_problem_not_an_index_error(tmp_path):
    for toml in ('modLoader = "javafml"\nloaderVersion = "[47,)"\n', "mods = []\n", "mods = 7\n", "mods = [1, 2]\n"):
        meta = modmeta.inspect(make_jar(tmp_path, {"META-INF/mods.toml": toml}), FORGE)
        assert "no [[mods]] entry" in meta.problem and meta.kind and not meta.unsure


@pytest.mark.parametrize("breakage", [
    lambda z: z.writestr("fabric.mod.json", "{ not json"),
    lambda z: z.writestr("fabric.mod.json", "[]"),
    lambda z: z.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1})),             # no id
    lambda z: z.writestr("fabric.mod.json", json.dumps({"id": "x", "depends": 5, "jars": "no"})),
])
def test_any_odd_fabric_metadata_is_a_problem_never_an_exception(tmp_path, breakage):
    p = tmp_path / "m.jar"
    with zipfile.ZipFile(p, "w") as z:
        breakage(z)
    meta = modmeta.inspect(p, ("fabric.mod.json",))
    assert meta.problem or meta.id                       # either it was read, or it says why not: no traceback


def test_a_jar_that_will_not_decompress_is_reported_not_raised(tmp_path, monkeypatch):
    p = make_jar(tmp_path, {"fabric.mod.json": json.dumps({"id": "x"})})
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, *a, **k: (_ for _ in ()).throw(zlib.error("invalid block type")))
    meta = modmeta.inspect(p, ("fabric.mod.json",))
    assert "unreadable" in meta.problem and "invalid block type" in meta.problem
    assert "not a readable jar" in modmeta.inspect(tmp_path / "missing.jar", ("fabric.mod.json",)).problem


def test_plugin_yml_block_scalars_do_not_swallow_the_keys_after_them():
    text = ("name: Greeter\nversion: '1.2'\ndescription: |\n  Says hello.\n  Twice.\nauthor: me\n"
            "depend:\n  - Vault\nloadbefore: >-\n  folded\n  text\nsoftdepend: [PlaceholderAPI]\n")
    d = modmeta.parse_yaml(text)
    assert d["description"] == "Says hello. Twice." and d["author"] == "me"            # the old reader stopped at the first indent
    assert d["depend"] == ["Vault"] and d["loadbefore"] == "folded text" and d["softdepend"] == ["PlaceholderAPI"]


def test_a_plugin_whose_dependencies_follow_a_block_description_is_understood(tmp_path):
    jar = make_jar(tmp_path, {"plugin.yml": "name: Greeter\ndescription: |\n  Long text\n  over lines\nversion: 1.0\ndepend: [Vault]\n"})
    meta = modmeta.inspect(jar, BUKKIT)
    assert meta.id == "greeter" and meta.description == "Long text over lines" and [n.id for n in meta.needs] == ["vault"]


def test_a_nested_jar_listed_twice_is_read_once(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("fabric.mod.json", json.dumps({"id": "inner", "version": "1"}))
    outer = make_jar(tmp_path, {"fabric.mod.json": json.dumps({"id": "outer", "version": "1", "jars": [
        {"file": "META-INF/jars/inner.jar"}, {"file": "META-INF/jars/inner.jar"}]}), "META-INF/jars/inner.jar": inner.getvalue()})
    meta = modmeta.inspect(outer, ("fabric.mod.json",))
    assert [n.id for n in meta.nested] == ["inner"] and set(meta.ids()) == {"outer", "inner"}


def test_a_plugin_descriptor_mc_cannot_read_is_not_called_corrupt_and_is_never_moved(make_server, tmp_path):
    s = make_server(loader="paper")
    put(s, "odd.jar", make_jar(tmp_path, {"plugin.yml": "version: 1.0\nmain: x.Y\n"}).read_bytes())            # valid YAML, no name for mc
    put(s, "broken.jar", make_jar(tmp_path, {"fabric.mod.json": "{ nope"}).read_bytes())
    found = {f.mod: f for f in moddoctor.check(s)}
    assert found["odd.jar"].kind == "unread" and not found["odd.jar"].action and "mc's limit" in found["odd.jar"].message
    s2 = make_server("pytest-f", port=25570)
    put(s2, "broken.jar", make_jar(tmp_path, {"fabric.mod.json": "{ nope"}, "b.jar").read_bytes())
    broken = [f for f in moddoctor.check(s2) if f.mod == "broken.jar"]
    assert broken and broken[0].kind == "corrupt" and broken[0].action == ("aside", "broken.jar")      # a truly broken JSON still is
    done, _ = moddoctor.fix(s)                                                              # the safe repair leaves it where it is
    assert not any("odd.jar" in line for line in done) and (s.mods_dir / "odd.jar").exists()


# ===================================================================== brackets are text
def test_an_error_message_with_brackets_is_printed_as_it_is(capsys):
    with pytest.raises(SystemExit):
        cli.handle_error(Fail("Couldn't read Sodium [Fabric] 1.2 [/red] [x]"), ["mods", "add"])
    assert "Couldn't read Sodium [Fabric] 1.2 [/red] [x]" in " ".join(capsys.readouterr().out.split())


def test_ok_and_warn_print_jar_names_literally(capsys):
    core.ok("Installed Sodium [Fabric] [/bold] 1.2.jar")
    core.warn("Removed [red]Lithium[/red]")
    out = capsys.readouterr().out
    assert "Sodium [Fabric] [/bold] 1.2.jar" in out and "[red]Lithium[/red]" in out


def test_a_chat_line_that_closes_a_markup_tag_cannot_break_mc_game_feed(make_server, monkeypatch):
    s = make_server()
    monkeypatch.setattr(cli, "one", lambda: s)
    monkeypatch.setattr(game, "feed", lambda srv, lines=25: [("12:00", "chat", "<Mallory> [/red] [bold]hi[/bold] [x]"),
                                                            ("12:01", "join", "Steve joined [the game]")])
    r = CliRunner().invoke(cli.app, ["game", "feed"])
    assert r.exit_code == 0 and "<Mallory> [/red] [bold]hi[/bold] [x]" in " ".join(r.output.split())
    assert "Steve joined [the game]" in " ".join(r.output.split())


def test_the_dashboard_survives_brackets_in_toasts_tables_and_dialogs(make_server):
    s = make_server()
    s.mods_dir.mkdir()
    (s.dir / "mods.lock.json").write_text(json.dumps({"schema": 1, "mods": {}, "manual": []}))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(150, 60)) as pilot:
            await ready(app, pilot)
            text = "Sodium [Fabric] [/red] [bold 1.2.jar"
            app.notify(text, severity="warning")                                  # a stray closing tag used to raise in the toast
            app.action_tab("mods")
            pane = app.pane("mods")
            table = pane.query_one("#mods-table")
            table.add_row(text, "1", "", "", "", key="x")
            app.push_screen(Confirm(f"Remove {text} from 'a'?", "Remove"))
            await pilot.pause(0.6)
            assert app.is_running
            assert any(n.message == text for n in app._notifications)
            assert table.get_row_at(table.row_count - 1)[0].plain == text         # the cell shows what the name is
            await pilot.press("escape")
    import asyncio
    asyncio.run(go())


def test_a_failing_search_or_mod_list_is_a_message_not_the_end_of_the_dashboard(make_server, monkeypatch):
    s = make_server()
    s.mods_dir.mkdir()

    def boom(*a, **k):
        raise urllib.error.HTTPError("https://api.modrinth.com/v2/search", 403, "Forbidden", {}, None)
    monkeypatch.setattr(mods, "search", boom)
    monkeypatch.setattr(mods, "sync", lambda srv: (_ for _ in ()).throw(KeyError("project_id")))
    monkeypatch.setattr(tui.datapacks, "search", lambda srv, q: (_ for _ in ()).throw(ValueError("bad reply")))

    async def go():
        app = tui.Dashboard(target=s.name)
        async with app.run_test(size=(150, 60)) as pilot:
            await ready(app, pilot)
            for worker in (app.search_mods(s, "sodium"), app.search_datapacks(s, "terrain"), app.load_mods(s, check_updates=True)):
                await worker.wait()
            await pilot.pause(0.3)
            assert app.is_running
            messages = [n.message for n in app._notifications]
            assert any("HTTPError" in m for m in messages) and any("ValueError: bad reply" in m for m in messages)
            assert any("KeyError" in m for m in messages)
    import asyncio
    asyncio.run(go())


# ===================================================================== EasyAuth
@pytest.fixture
def easyauth(make_server, monkeypatch):
    s = make_server()
    s.mods_dir.mkdir()
    sent = []
    monkeypatch.setattr(core.Server, "has_mod", lambda self, prefix: True)
    monkeypatch.setattr(core.Server, "accepting", lambda self: True)
    monkeypatch.setattr(core.Server, "run_and_show", lambda self, cmd, wait=1.5: sent.append(cmd))
    return s, sent


@pytest.mark.parametrize("bad", ["hunter 2", "hunter2\nop Mallory", "pw\r\nstop", "", "tab\tx", "x" * 200])
def test_a_password_that_could_become_a_second_command_is_refused(easyauth, bad):
    s, sent = easyauth
    with pytest.raises(Fail):
        players.password_set(s, "Steve", bad)
    assert sent == []


def test_auth_commands_check_the_name_and_use_the_known_spelling(easyauth):
    s, sent = easyauth
    (s.dir / "usercache.json").write_text(json.dumps([{"name": "Steve", "uuid": "u"}]))
    for bad in ("bad name", "Steve\nstop", "@a", ""):
        with pytest.raises(Fail):
            players.password_reset(s, bad)
        with pytest.raises(Fail):
            players.password_set(s, bad, "pw")
    assert sent == []
    players.password_reset(s, "steve")
    players.password_set(s, "STEVE", "s3cret-pw")
    assert sent == ["auth remove Steve", "auth update Steve s3cret-pw"]


def test_cracked_mode_follows_the_loader_table(make_server, monkeypatch):
    added = []
    monkeypatch.setattr(mods, "add", lambda s, names, *a, **k: added.append((s.loader, names)))
    monkeypatch.setattr(core.Server, "has_mod", lambda self, prefix: False)
    for loader in ("paper", "vanilla", "forge"):
        s = make_server(f"pytest-{loader}", loader=loader, props={"online-mode": "true"}, port=25600 + len(loader))
        with pytest.raises(Fail, match="can't run a login mod"):
            players.set_cracked(s, True, migrate=False)
    quilt = make_server("pytest-quilt", loader="quilt", props={"online-mode": "true"}, port=25620)
    players.set_cracked(quilt, True, migrate=False)                                # Quilt runs EasyAuth like Fabric does
    assert ("quilt", ["easyauth"]) in added and quilt.prop("online-mode") == "false"


# ===================================================================== speedtest
class FakeSock:
    """A socket that answers like a (possibly odd) Minecraft server."""

    def __init__(self, reply):
        self.buf, self.sent = reply, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, t):
        pass

    def sendall(self, data):
        self.sent.append(data)
        if len(data) == 10 and data[1:2] == b"\x01":                              # the ping: echo its token like a server does
            self.buf += data

    def recv(self, n):
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def status_reply(info=None, raw=None):
    body = raw if raw is not None else b"\x00" + speedtest._varint(len(json.dumps(info))) + json.dumps(info).encode()
    return speedtest._varint(len(body)) + body


@pytest.mark.parametrize("reply", [
    speedtest._varint(1) + b"\x00",                                   # a status packet with nothing in it: IndexError
    speedtest._varint(2) + b"\x00\x80",                               # a string length that never ends
    speedtest._varint(1 << 30) + b"\x00",                             # claims a gigabyte
    speedtest._varint(0),
    b"",
])
def test_a_short_or_absurd_status_reply_is_an_error_not_an_exception(monkeypatch, reply):
    monkeypatch.setattr(speedtest.socket, "create_connection", lambda addr, timeout=None: FakeSock(reply))
    with pytest.raises((ConnectionError, ValueError)):
        speedtest.status_ping_once("127.0.0.1", 25565)
    out = speedtest.measure_address("odd server", "127.0.0.1", 25565, samples=2)
    assert out["ok"] == 0 and out["error"]                            # recorded as a failed sample


def test_a_normal_status_reply_still_works(monkeypatch):
    reply = status_reply({"version": {"name": "26.3"}, "players": {"online": 1, "max": 10}})
    monkeypatch.setattr(speedtest.socket, "create_connection", lambda addr, timeout=None: FakeSock(reply))
    one = speedtest.status_ping_once("127.0.0.1", 25565)
    assert one["info"]["players"] == {"online": 1, "max": 10} and one["ping"] >= 0


def test_the_report_copes_with_networkquality_leaving_out_the_idle_latency():
    report = {"server": "main", "internet": {"down": 120.0, "up": 20.0, "idle_rtt": None, "interface": "en0", "via_vpn": False,
                                              "responsiveness": None, "player_estimate": 8}}
    text = speedtest.format_report(report)
    assert "idle latency unknown" in text and "download 120 Mbit/s" in text


# ===================================================================== the world is where the server says it is
def test_stats_and_the_summary_follow_a_renamed_world_and_never_measure_the_whole_folder(make_server, monkeypatch):
    s = make_server(props={"level-name": "survival"})
    uuid = "11111111-2222-3333-4444-555555555555"
    (s.dir / "survival" / "stats").mkdir(parents=True)
    (s.dir / "survival" / "stats" / f"{uuid}.json").write_text(json.dumps({"stats": {"minecraft:custom": {"minecraft:deaths": 4}}}))
    assert game.player_stats(s, uuid)["deaths"] == 4
    (s.dir / "survival" / "level.dat").write_bytes(b"x" * 1000)
    (s.dir / "big.log").write_bytes(b"y" * 5_000_000)
    assert game.overview(s)["world_mb"] < 1
    blank = make_server("pytest-blank", props={"level-name": ""}, port=25570)           # an empty level-name means "world"
    (blank.dir / "big.log").write_bytes(b"y" * 5_000_000)
    assert game.overview(blank)["world_mb"] == 0


# ===================================================================== small things
def test_modconfig_fix_does_not_print_what_its_caller_prints(make_server, capsys):
    s = make_server()
    (s.dir / "config").mkdir()
    (s.dir / "config" / "broken.json").write_text("{ nope")
    item = modconfig.Item("config/broken.json", "", "error", "broken.json is not valid JSON.", (), ("aside", "config/broken.json"))
    said = []
    assert len(modconfig.fix(s, [item])) == 1 and capsys.readouterr().out == ""
    (s.dir / "config" / "broken.json").write_text("{ nope")
    modconfig.fix(s, [item], say=said.append)
    assert len(said) == 1


def test_alerts_joins_takes_on_or_off_and_nothing_else():
    run = CliRunner().invoke
    assert run(cli.app, ["alerts", "joins", "ON"]).exit_code == 0 and core.setting("webhook_joins") is True
    assert run(cli.app, ["alerts", "joins", "off"]).exit_code == 0 and core.setting("webhook_joins") is False
    r = run(cli.app, ["alerts", "joins", "maybe"])
    assert r.exit_code == 1 and isinstance(r.exception, Fail) and "Say:" in str(r.exception)
    assert core.setting("webhook_joins") is False                                          # the answer "maybe" changed nothing


def test_add_jar_help_is_not_about_fabric_only():
    out = CliRunner().invoke(cli.app, ["mods", "add-jar", "--help"]).output
    assert "plugin" in out and "Fabric mod" not in out


def test_the_event_log_trim_is_atomic(monkeypatch):
    for n in range(events.KEEP + 300):
        events.add("a", "info", f"line {n}")
    events._trim(events.path())
    lines = events.path().read_text().splitlines()
    assert len(lines) == events.KEEP and json.loads(lines[-1])["text"] == f"line {events.KEEP + 299}"
    assert not list(events.path().parent.glob(".*events*.tmp")) and not events.path().with_suffix(".tmp").exists()
    before = events.path().read_text()
    monkeypatch.setattr(events, "write_atomic", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    events._trim(events.path())                                        # an error is swallowed and the log is untouched
    assert events.path().read_text() == before


def test_the_metrics_prune_is_atomic(monkeypatch):
    now = time.time()
    old, new = {"ts": now - 90 * 86400}, {"ts": now - 60}
    metrics.append(old)
    metrics.append(new)
    metrics.prune(now)
    assert [json.loads(line)["ts"] for line in metrics.path().read_text().splitlines()] == [new["ts"]]
    assert not metrics.path().with_suffix(".tmp").exists()
    before = metrics.path().read_text()
    monkeypatch.setattr(metrics, "write_atomic", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    metrics.prune(now)
    assert metrics.path().read_text() == before


def test_the_proxy_password_file_is_written_whole_and_private(monkeypatch, assert_owner_only):
    first = vpn._proxy_password()
    assert_owner_only(vpn.PROXY_FILE)
    assert first in vpn.PROXY_FILE.read_text()
    assert vpn._proxy_password() == first                              # kept, not remade
    vpn.PROXY_FILE.unlink()
    monkeypatch.setattr(atomic.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        vpn._proxy_password()
    assert not vpn.PROXY_FILE.exists() and not list(vpn.PROXY_FILE.parent.glob(".*.tmp"))      # never an empty file that looks made


# ===================================================================== downloads stop at their cap
class Stream:
    """An endless download that counts what was asked of it."""

    def __init__(self, length=None):
        self.served, self.headers = 0, ({"Content-Length": str(length)} if length else {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        self.served += n
        return b"z" * n


def test_a_download_with_a_cap_stops_as_soon_as_it_is_clearly_too_big(monkeypatch, tmp_path):
    import urllib.request
    stream = Stream()
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: stream)
    with pytest.raises(Fail, match="bigger than the 3 MB allowed"):
        core.download("https://example.invalid/pack.zip", tmp_path / "pack.zip", max_bytes=3_000_000)
    assert stream.served <= 5 * (1 << 20) and list(tmp_path.iterdir()) == []         # a few chunks, not the whole file; no part file
    announced = Stream(length=900_000_000)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: announced)
    with pytest.raises(Fail, match="more than the 3 MB allowed"):
        core.download("https://example.invalid/pack.zip", tmp_path / "pack.zip", max_bytes=3_000_000)
    assert announced.served == 0                                                       # refused on the header alone


def test_a_resource_pack_link_to_a_huge_file_is_refused_while_reading(make_server, monkeypatch):
    import urllib.request
    s = make_server()
    stream = Stream()
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: stream)
    with pytest.raises(Fail, match="allowed"):
        resourcepack.set_pack(s, "https://example.invalid/huge.zip")
    assert stream.served < (resourcepack.MAX_MB + 2) * 1_000_000 and s.prop("resource-pack") == ""
