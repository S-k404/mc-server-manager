"""Ways mc used to lose or duplicate data, each with the input that did it: RCON double sends, a Paper restore that installed the
Nether as the overworld, half-written backups and files, checks done outside the lock, `datapack remove ..`, and more."""
import json
import os
import shutil
import sys
import threading
import time
import zipfile
import zlib
from pathlib import Path

import pytest

from mcctl import atomic, backups, config, core, datapacks, files, mods, moddoctor, servers, upgrade
from mcctl.core import Fail
from mcctl.rcon import AUTH, Rcon, RconError, RconTimeout, decode, encode
from test_moddoctor import fabric_jar, put
from test_rcon import PASSWORD, FakeMinecraftRcon
from test_upgrade import _server_with_world_and_mods, _stub_network


# ===================================================================== RCON: a command is never sent twice
class Controlled(FakeMinecraftRcon):
    """The fake Minecraft, with commands that think for a while and connections that can be cut."""

    def __init__(self, replies):
        super().__init__(replies)
        self.delay = {}
        self.conns = []

    def handle(self, conn):
        self.conns.append(conn)
        authed = False
        with conn:
            while True:
                try:
                    data = conn.recv(1460)
                except OSError:
                    return
                if not data:
                    return
                pkt = decode(data)
                if pkt is None or pkt[3]:
                    return
                req_id, kind, body, _ = pkt
                if kind == AUTH:
                    authed = body == PASSWORD
                    conn.sendall(encode(req_id if authed else -1, 2, ""))
                elif not authed:
                    return
                elif kind == 2:
                    self.commands.append(body)
                    time.sleep(self.delay.get(body, 0))
                    try:
                        conn.sendall(encode(req_id, 0, self.replies.get(body, f"ran {body}")))
                    except OSError:
                        return

    def cut_all(self):
        for c in self.conns:
            try:
                c.shutdown(2)
            except OSError:
                pass
        time.sleep(0.05)


@pytest.fixture
def fake():
    srv = Controlled({})
    srv.start()
    yield srv
    srv.close()


def test_a_command_the_server_is_slow_to_answer_runs_once_not_three_times(fake):
    fake.delay["give Steve diamond 64"] = 0.8
    r = Rcon("127.0.0.1", fake.port, PASSWORD, timeout=0.25)
    with pytest.raises(RconTimeout, match="may still run it"):
        r.command("give Steve diamond 64")
    time.sleep(1.0)                                                       # the server finishes thinking
    assert fake.commands.count("give Steve diamond 64") == 1             # and nothing was sent again
    assert r.command("list") == "ran list"                               # the next command gets a fresh connection


def test_a_slow_command_can_be_given_more_time(fake):
    fake.delay["save-all flush"] = 0.6
    r = Rcon("127.0.0.1", fake.port, PASSWORD, timeout=0.2)
    assert r.command("save-all flush", timeout=5) == "ran save-all flush"
    assert fake.commands == ["save-all flush"]


def test_a_connection_the_server_closed_is_replaced_before_the_command_is_sent(fake):
    r = Rcon("127.0.0.1", fake.port, PASSWORD)
    assert r.command("first") == "ran first"
    fake.cut_all()                                                        # the server restarted: our idle socket is dead
    assert r.command("second") == "ran second"
    assert fake.commands == ["first", "second"]                          # each exactly once


def test_a_server_that_cannot_be_reached_is_an_error_not_a_hang():
    r = Rcon("127.0.0.1", 1, PASSWORD, timeout=0.3)
    with pytest.raises(RconError, match="cannot reach"):
        r.command("list")


def test_the_console_is_not_used_to_repeat_a_command_rcon_already_holds(make_server, monkeypatch):
    s = make_server()
    s.state_dir.mkdir(exist_ok=True)

    class Client:
        def command(self, cmd, timeout=None):
            raise RconTimeout("no answer within 8 s")
    sent = []
    monkeypatch.setattr(core.Server, "rcon", lambda self: Client())
    monkeypatch.setattr(core.Server, "accepting", lambda self: True)
    monkeypatch.setattr(core.Server, "send", lambda self, command: sent.append(command))
    with pytest.raises(Fail, match="did not answer in time"):
        s.run("give Steve diamond 64")
    assert sent == []                                                     # not typed into the console as a second copy
    s.run("list", wait=0)                                                 # a question is harmless to ask twice
    assert sent == ["list"]


def test_which_commands_may_be_repeated():
    for ok_ in ("list", "tick query", "seed", "save-on", "save-all flush", "time query day", "LIST"):
        assert core.is_idempotent(ok_)
    for bad in ("give Steve diamond 64", "tp a b", "kick x", "op x", "listing", "time set day", "stop"):
        assert not core.is_idempotent(bad)


# ===================================================================== backups
def paper(make_server, name="pytest-paper"):
    return make_server(name, loader="paper")


def paper_world(s, order=("world_the_end", "world_nether", "world")):
    for name in order:                                                    # created in the "wrong" order on purpose
        d = s.dir / name
        d.mkdir()
        (d / "level.dat").write_bytes(name.encode())
        (d / "region").mkdir()
        (d / "region" / "r.0.0.mca").write_bytes(b"r-" + name.encode())


def check_paper_layout(s):
    assert (s.dir / "world" / "level.dat").read_bytes() == b"world"
    assert (s.dir / "world_nether" / "level.dat").read_bytes() == b"world_nether"
    assert (s.dir / "world_the_end" / "level.dat").read_bytes() == b"world_the_end"
    assert not (s.dir / "world" / "world_nether").exists()                # not buried inside the overworld


@pytest.mark.parametrize("reverse", [False, True])
def test_restoring_a_paper_backup_puts_each_dimension_back_whatever_order_the_disk_lists_them(make_server, monkeypatch, reverse):
    s = paper(make_server)
    paper_world(s)
    made = backups.make_backup(s)
    for name in ("world", "world_nether", "world_the_end"):
        shutil.rmtree(s.dir / name)
    real = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, pattern: iter(sorted(real(self, pattern), reverse=reverse)))   # the disk's order
    backups.restore(s, made.name)
    monkeypatch.undo()
    check_paper_layout(s)


def test_the_overworld_sorts_before_the_nether_and_the_end():
    paths = [Path("/t/world_the_end/level.dat"), Path("/t/world_nether/level.dat"), Path("/t/world/level.dat"),
             Path("/t/world-before-x/world_nether/level.dat")]
    assert [p.parent.name for p in sorted(paths, key=backups._overworld_order)][:3] == ["world", "world_nether", "world_the_end"]
    assert sorted(paths, key=backups._overworld_order)[-1].parent.name == "world_nether"       # one folder deeper: last


def test_a_world_that_was_moved_aside_brings_its_nether_and_end_back_from_inside_the_folder(make_server):
    s = paper(make_server)
    paper_world(s)
    made = backups.make_backup(s)
    backups.restore(s, made.name)                                         # moves the live world (all three folders) aside
    kept = next(p for p in s.backups_dir.iterdir() if p.is_dir() and p.name.startswith("world-before-restore"))
    assert (kept / "world_nether" / "level.dat").exists()                 # that is where move_world_aside keeps them
    shutil.rmtree(s.dir / "world")
    shutil.rmtree(s.dir / "world_nether")
    shutil.rmtree(s.dir / "world_the_end")
    backups.world_import(s, kept)
    check_paper_layout(s)


def running_server(make_server, monkeypatch):
    s = make_server()
    (s.world_dir / "region").mkdir(parents=True)
    (s.world_dir / "level.dat").write_bytes(b"level")
    (s.world_dir / "region" / "r.mca").write_bytes(b"region")
    sent = []
    monkeypatch.setattr(core.Server, "accepting", lambda self: True)
    monkeypatch.setattr(core.Server, "run", lambda self, cmd, wait=1.5, timeout=None: sent.append((cmd, timeout)) or "")
    return s, sent


def test_a_backup_interrupted_half_way_leaves_no_zip_and_turns_saving_back_on(make_server, monkeypatch):
    s, sent = running_server(make_server, monkeypatch)
    calls = []
    real = zipfile.ZipFile.write

    def write(self, *a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(self, *a, **k)
    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    with pytest.raises(KeyboardInterrupt):
        backups.make_backup(s)
    assert [c for c, _ in sent] == ["save-off", "save-all flush", "save-on"]
    assert list(s.backups_dir.iterdir()) == []                            # neither world-....zip nor world-....zip.part


def test_the_backup_is_not_listed_while_it_is_being_written(make_server, monkeypatch):
    s, _ = running_server(make_server, monkeypatch)
    seen = []
    real = zipfile.ZipFile.write

    def write(self, *a, **k):
        seen.append([p.name for p in backups.list_backups(s)])
        return real(self, *a, **k)
    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    made = backups.make_backup(s)
    assert seen and all(names == [] for names in seen)                    # a half zip is never taken for a backup
    assert [p.name for p in backups.list_backups(s)] == [made.name] and not list(s.backups_dir.glob("*.part"))


def test_a_file_that_vanishes_while_it_is_being_backed_up_is_skipped_not_fatal(make_server, monkeypatch):
    s, _ = running_server(make_server, monkeypatch)
    (s.world_dir / "tmp.dat").write_bytes(b"gone soon")
    real = zipfile.ZipFile.write

    def write(self, filename, *a, **k):
        if str(filename).endswith("tmp.dat"):
            raise FileNotFoundError(filename)
        return real(self, filename, *a, **k)
    monkeypatch.setattr(zipfile.ZipFile, "write", write)
    made = backups.make_backup(s)
    with zipfile.ZipFile(made) as z:
        assert "world/level.dat" in z.namelist() and "world/tmp.dat" not in z.namelist()
    assert backups.status(made) == "verified"


def test_saving_is_turned_back_on_even_when_the_flush_fails_and_the_flush_gets_time(make_server, monkeypatch):
    s, sent = running_server(make_server, monkeypatch)

    def run(self, cmd, wait=1.5, timeout=None):
        sent.append((cmd, timeout))
        if cmd == "save-all flush":
            raise Fail("did not answer in time")
        return ""
    monkeypatch.setattr(core.Server, "run", run)
    with pytest.raises(Fail, match="did not answer"):
        backups.make_backup(s)
    assert [c for c, _ in sent] == ["save-off", "save-all flush", "save-on"]
    assert dict(sent)["save-all flush"] >= 60                             # flushing a big world takes far longer than 8 s


def test_save_on_is_retried_and_a_failure_is_said_loudly(make_server, monkeypatch):
    s, sent = running_server(make_server, monkeypatch)
    monkeypatch.setattr(backups.time, "sleep", lambda secs: None)
    attempts, said = [], []

    def run(self, cmd, wait=1.5, timeout=None):
        if cmd == "save-on":
            attempts.append(1)
            if len(attempts) < 3:
                raise Fail("busy")
        return ""
    monkeypatch.setattr(core.Server, "run", run)
    backups.make_backup(s)
    assert len(attempts) == 3                                             # the third try worked
    attempts.clear()
    monkeypatch.setattr(core.Server, "run", lambda self, cmd, wait=1.5, timeout=None: (_ for _ in ()).throw(Fail("down")) if cmd == "save-on" else "")
    monkeypatch.setattr(backups, "warn", said.append)
    backups.make_backup(s)
    assert any("turn world saving back on" in w and "save-on" in w for w in said)


def test_a_zip_that_will_not_even_decompress_is_corrupt_not_a_crash(make_server, monkeypatch):
    s = make_server()
    s.backups_dir.mkdir(parents=True)
    p = s.backups_dir / "world-1.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("world/level.dat", b"x" * 1000)
    monkeypatch.setattr(zipfile.ZipFile, "testzip", lambda self: (_ for _ in ()).throw(zlib.error("invalid stored block lengths")))
    out = backups.verify(p)
    assert out["ok"] is False and "invalid stored block" in out["problem"] and backups.status(p) == "corrupt"


def test_the_sizes_used_for_the_disk_check_survive_a_file_disappearing(make_server, monkeypatch):
    s = make_server()
    (s.world_dir / "r").mkdir(parents=True)
    (s.world_dir / "r" / "a").write_bytes(b"123")
    assert backups.world_bytes(s) == 3 and backups.unpacked_bytes(s.world_dir) == 3
    monkeypatch.setattr(core.os, "scandir", lambda path: (_ for _ in ()).throw(FileNotFoundError(path)))
    assert backups.world_bytes(s) == 0                                    # counted as nothing, not a traceback


def test_an_export_to_a_place_that_cannot_be_written_fails_before_the_world_is_zipped(make_server, monkeypatch, tmp_path):
    s, sent = running_server(make_server, monkeypatch)
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    with pytest.raises(Fail, match="Can't write to"):
        backups.world_export(s, blocker / "inside")
    assert sent == [] and not s.backups_dir.exists()                      # nothing was paused or zipped
    out = backups.world_export(s, tmp_path / "new" / "folder")            # a folder that does not exist yet is made
    assert out.exists() and out.parent == tmp_path / "new" / "folder"


# ===================================================================== checks that happen inside the lock
def holds_lock(s):
    return str(s.dir / ".mc-lock") in core._held.__dict__.get("locks", {})


@pytest.fixture
def stopped_check(monkeypatch):
    seen = []
    monkeypatch.setattr(core.Server, "require_stopped", lambda self, action: seen.append((action, holds_lock(self))))
    return seen


def test_restore_import_delete_rename_and_world_rename_check_the_server_is_stopped_while_holding_the_lock(make_server, stopped_check):
    s = make_server()
    (s.world_dir).mkdir()
    (s.world_dir / "level.dat").write_bytes(b"level")
    made = backups.make_backup(s)
    backups.restore(s, made.name)
    backups.world_import(s, made)
    servers.rename_world(s, "newworld")
    servers.rename("pytest-a", "pytest-b")
    servers.delete("pytest-b")
    assert [a for a, _ in stopped_check] == ["restore a backup", "import a world", "rename its world", "rename it", "delete it"]
    assert all(held for _, held in stopped_check), stopped_check          # a start cannot slip in between the check and the work


def test_upgrade_and_clone_check_while_holding_the_lock_too(make_server, monkeypatch, stopped_check):
    s = _server_with_world_and_mods(make_server)
    _stub_network(monkeypatch, {})
    upgrade.apply(upgrade.UpgradePlan(s, "1.21.4", 22, "0.17.0"))
    servers.clone(s.name, "pytest-copy", with_world=True)
    assert [a for a, _ in stopped_check] == ["upgrade it", "copy its world"] and all(held for _, held in stopped_check)


def test_clone_refuses_a_busy_original_a_full_disk_and_a_port_that_is_taken(make_server, monkeypatch):
    s = make_server()
    (s.world_dir).mkdir()
    (s.world_dir / "level.dat").write_bytes(b"level")
    make_server("pytest-other", port=25570)
    with pytest.raises(Fail, match="belongs to another server"):
        servers.clone(s.name, "c1", port=25570)
    monkeypatch.setattr(servers, "port_open", lambda host, port, timeout=1.0: True)
    with pytest.raises(Fail, match="already using port"):
        servers.clone(s.name, "c2", port=25999)
    monkeypatch.undo()
    monkeypatch.setattr(core.shutil, "disk_usage", lambda p: type("U", (), {"free": 2**29, "total": 2**40, "used": 0})())
    with pytest.raises(Fail, match="Not enough free disk space to copy"):
        servers.clone(s.name, "c3", port=25999)
    monkeypatch.undo()
    assert not any((core.SERVERS / n).exists() for n in ("c1", "c2", "c3"))


def test_a_clone_that_fails_half_way_leaves_no_half_server(make_server, monkeypatch):
    s = make_server()

    def broken(src, dst, ignore=None, **kw):
        Path(dst).mkdir(parents=True)
        (Path(dst) / "instance.json").write_text(Path(src, "instance.json").read_text())      # the copy of the original's config
        raise OSError("disk full")
    monkeypatch.setattr(servers.shutil, "copytree", broken)
    with pytest.raises(OSError):
        servers.clone(s.name, "pytest-half", port=25999)
    assert not (core.SERVERS / "pytest-half").exists()                    # it would have shown up as a second server on the same port


def test_a_clone_holds_the_originals_lock_while_it_copies(make_server, monkeypatch):
    s = make_server()
    held = []
    real = shutil.copytree
    monkeypatch.setattr(servers.shutil, "copytree", lambda *a, **k: held.append(holds_lock(s)) or real(*a, **k))
    servers.clone(s.name, "pytest-copy", port=25999)
    assert held == [True]


# ===================================================================== server.properties
def test_two_changes_made_at_once_are_both_kept(make_server):
    s = make_server()
    errors = []

    def writer(prefix):
        try:
            for n in range(40):
                s.set_prop(f"{prefix}{n}", n)
        except BaseException as e:                                        # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=writer, args=(p,)) for p in ("a", "b", "c")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    props = s.props()
    assert all(props.get(f"{p}{n}") == str(n) for p in "abc" for n in range(40))      # none of the 120 lost an update


def test_set_prop_replaces_the_file_whole_and_keeps_its_permissions(make_server, monkeypatch):
    s = make_server()
    path = s.dir / "server.properties"
    os.chmod(path, 0o640)
    s.set_prop("motd", "hello")
    assert s.prop("motd") == "hello"
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o640
    assert not list(s.dir.glob(".server.properties.*"))
    monkeypatch.setattr(atomic.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    before = path.read_text()
    with pytest.raises(OSError):
        s.set_prop("motd", "other")
    assert path.read_text() == before and not list(s.dir.glob(".server.properties.*"))        # the old file, whole


# ===================================================================== mods and datapacks are moved, never deleted
def fake_http(table):
    def http(url, data=None):
        for key, value in table.items():
            if key in url:
                return value(data) if callable(value) else value
        raise AssertionError(f"unexpected request {url}")
    return http


def removed(s):
    folder = s.backups_dir / "mods-removed"
    return sorted(p.name.split("-", 2)[-1] for p in folder.iterdir()) if folder.exists() else []


def test_removing_a_mod_keeps_the_jar_in_backups(make_server, monkeypatch):
    s = make_server()
    put(s, "alpha.jar", fabric_jar("alpha"))
    put(s, "beta.jar", fabric_jar("beta"))
    monkeypatch.setattr(mods, "http", fake_http({"/version_files": {}, "/projects?": []}))
    mods.remove(s, ["alpha.jar"])
    assert sorted(p.name for p in s.mods_dir.iterdir()) == ["beta.jar"] and removed(s) == ["alpha.jar"]


def test_an_update_keeps_the_old_jar_and_a_jar_taken_out_by_hand_is_not_resurrected(make_server, monkeypatch):
    s = make_server()
    put(s, "old-1.0.jar", fabric_jar("m", "1.0"))
    put(s, "other.jar", fabric_jar("other"))
    sha = core.sha1(s.mods_dir / "old-1.0.jar")
    lock = {"p1": mods.ModEntry("p1", "m", "M", "v1", "1.0", "old-1.0.jar", sha),
            "p2": mods.ModEntry("p2", "other", "Other", "v2", "1.0", "other.jar", "e" * 40)}
    mods.write_lock(s, lock, [])
    asked = {}
    monkeypatch.setattr(mods, "http", lambda url, data=None: asked.update(body=data) or {})
    (s.mods_dir / "other.jar").unlink()                                   # removed by hand: the lock still has it
    assert mods.updates_available(s) == {}
    assert asked["body"]["hashes"] == [sha]                               # only the jar that is still there is asked about
    new = {"id": "v9", "version_number": "2.0", "files": [{"primary": True, "filename": "new-2.0.jar", "url": "u",
                                                           "hashes": {"sha1": "f" * 40}}]}
    monkeypatch.setattr(mods, "updates_available", lambda srv: {"p1": new})
    monkeypatch.setattr(mods, "install_version", lambda srv, v, title: put(srv, "new-2.0.jar", fabric_jar("m", "2.0")))
    monkeypatch.setattr(mods, "http", fake_http({"/version_files": {}, "/projects?": []}))
    mods.update(s)
    assert sorted(p.name for p in s.mods_dir.iterdir()) == ["new-2.0.jar"] and removed(s) == ["old-1.0.jar"]


def test_move_aside_says_so_when_the_jar_is_gone_and_never_overwrites(make_server):
    s = make_server()
    assert moddoctor.move_aside(s, "nothing.jar", "x") is None
    for _ in range(3):                                                    # the same name three times in one second
        put(s, "same.jar", b"1")
        assert moddoctor.move_aside(s, "same.jar", "x").exists()
    assert len(list((s.backups_dir / "mods-removed").iterdir())) == 3


@pytest.mark.parametrize("bad", ["..", ".", "", "a/b", "../x", "x/", "..\\x"])
def test_datapack_remove_cannot_be_pointed_at_the_world_or_outside_it(make_server, bad):
    s = make_server()
    (s.world_dir / "datapacks").mkdir(parents=True)
    (s.world_dir / "level.dat").write_bytes(b"level")
    (s.world_dir / "datapacks" / "pack.zip").write_bytes(b"zip")
    with pytest.raises(Fail):
        datapacks.remove(s, bad)
    assert (s.world_dir / "level.dat").read_bytes() == b"level" and (s.world_dir / "datapacks" / "pack.zip").exists()
    assert not (s.backups_dir / "datapacks").exists()                     # nothing was moved anywhere
    datapacks.remove(s, "pack.zip")                                       # the real one still works
    assert (s.backups_dir / "datapacks" / "pack.zip").exists()


def test_a_file_name_from_the_network_cannot_leave_its_folder(make_server, monkeypatch):
    s = make_server()
    (s.world_dir / "datapacks").mkdir(parents=True)
    monkeypatch.setattr(datapacks, "download", lambda *a, **k: pytest.fail("wrote outside the folder"))
    bad = {"id": "v", "version_number": "1", "files": [{"primary": True, "filename": "../../evil.zip", "url": "u", "hashes": {"sha1": "0" * 40}}]}
    monkeypatch.setattr(datapacks.mods, "http", fake_http({"/search": {"hits": []},
                                                           "/project/": {"id": "p", "slug": "x", "title": "X", "project_type": "datapack"}}))
    monkeypatch.setattr(datapacks.mods, "latest_version", lambda *a, **k: bad)
    with pytest.raises(Fail, match="unsafe datapack file name"):
        datapacks.install(s, ["x"])
    monkeypatch.setattr(moddoctor.mods, "latest_version", lambda *a, **k: {"files": [{"primary": True, "filename": "../x.jar", "url": "u", "hashes": {"sha1": "0" * 40}}]})
    monkeypatch.setattr(moddoctor, "download", lambda *a, **k: pytest.fail("wrote outside the folder"))
    with pytest.raises(Fail, match="unsafe mod file name"):
        moddoctor.install_needed(s, "some-lib")


# ===================================================================== the client pack
@pytest.mark.parametrize("loader, key", [("fabric", "fabric-loader"), ("quilt", "quilt-loader"), ("neoforge", "neoforge"), ("forge", "forge")])
def test_the_client_pack_names_the_servers_own_loader(make_server, monkeypatch, tmp_path, loader, key):
    s = make_server(loader=loader, loader_version="1.2.3")
    monkeypatch.setattr(upgrade.mods, "sync", lambda srv: ({}, []))
    out = upgrade.export_client_pack(s, tmp_path / "packs")                # the folder does not exist yet
    index = json.loads(zipfile.ZipFile(out).read("modrinth.index.json"))
    assert index["dependencies"] == {"minecraft": "26.3", key: "1.2.3"} and not list(out.parent.glob("*.part"))


@pytest.mark.parametrize("loader", ["paper", "vanilla"])
def test_paper_and_vanilla_have_no_client_pack(make_server, monkeypatch, tmp_path, loader):
    s = make_server(loader=loader)
    monkeypatch.setattr(upgrade.mods, "sync", lambda srv: pytest.fail("looked at mods of a server that has none for players"))
    with pytest.raises(Fail, match="no mods for players"):
        upgrade.export_client_pack(s, tmp_path)
    assert list(tmp_path.iterdir()) == []


# ===================================================================== files
def test_a_save_keeps_the_old_file_whole_when_the_disk_fails(make_server, monkeypatch):
    s = make_server()
    (s.dir / "notes.txt").write_text("old text")
    monkeypatch.setattr(atomic.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("No space left on device")))
    with pytest.raises(Fail, match="nothing was changed"):
        files.save_text(s, "notes.txt", "new text")
    assert (s.dir / "notes.txt").read_text() == "old text" and not list(s.dir.glob(".notes.txt.*"))


def test_saving_instance_json_waits_for_a_settings_change_in_progress(make_server):
    s = make_server()
    text = (s.dir / "instance.json").read_text()
    order = []
    started = threading.Event()

    def other_writer():
        with core.file_lock(s.dir / ".mc-config.lock", "the agent changing a setting", wait=5):
            started.set()
            time.sleep(0.4)
            order.append("agent done")
    t = threading.Thread(target=other_writer)
    t.start()
    started.wait(2)
    files.save_text(s, "instance.json", text)
    order.append("save done")
    t.join()
    assert order == ["agent done", "save done"]                           # the save did not run over the other change


def test_saving_something_that_is_not_an_instance_is_refused_not_a_crash(make_server):
    s = make_server()
    for bad in ("[]", "null", '"text"', '{"schema": "2"}', '{"schema": 0}', '{"schema": true}', "{"):
        with pytest.raises(Fail, match="instance.json"):
            files.save_text(s, "instance.json", bad)
    assert json.loads((s.dir / "instance.json").read_text())["name"] == "pytest-a"


@pytest.mark.parametrize("raw", ["[]", "null", "7", '"x"', '{"schema": "2", "name": "a", "mc_version": "1"}',
                                 '{"schema": 0, "name": "a", "mc_version": "1"}', '{"schema": true, "name": "a", "mc_version": "1"}',
                                 '{"schema": 1.5, "name": "a", "mc_version": "1"}'])
def test_config_load_turns_odd_shapes_into_config_errors(tmp_path, raw):
    p = tmp_path / "instance.json"
    p.write_text(raw)
    with pytest.raises(config.ConfigError):
        config.load(p)


def test_a_big_file_is_copied_in_a_stream_with_the_disk_checked_and_no_half_file_left(make_server, monkeypatch, tmp_path):
    s = make_server()
    (s.dir / "config").mkdir()
    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(200_000))
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("read the whole file into memory"))
    dest = files.import_file(s, src, "config")
    monkeypatch.undo()
    assert dest.read_bytes() == src.read_bytes() and not list((s.dir / "config").glob("*.mc-part"))
    src2 = tmp_path / "other.bin"
    src2.write_bytes(b"x")
    monkeypatch.setattr(core.shutil, "disk_usage", lambda p: type("U", (), {"free": 2**29, "total": 2**40, "used": 0})())
    with pytest.raises(Fail, match="Not enough free disk space"):
        files.import_file(s, src2, "config")
    monkeypatch.undo()
    monkeypatch.setattr(files.shutil, "copyfile", lambda a, b: (Path(b).write_bytes(b"half"), (_ for _ in ()).throw(OSError("disk full")))[1])
    with pytest.raises(Fail, match="Couldn't copy"):
        files.import_file(s, src2, "config")
    assert not (s.dir / "config" / "other.bin").exists() and not list((s.dir / "config").glob("*.mc-part"))
