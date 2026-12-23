import json
import zipfile
from pathlib import Path

import pytest

from mcctl import core, loaders, mods, upgrade


@pytest.mark.parametrize("bad", ["../evil.jar", "/etc/passwd", "mods/../../x"])
def test_modpack_paths_cannot_escape(tmp_path, bad):
    with pytest.raises(core.Fail):
        upgrade._safe_path(tmp_path, bad)


def test_modpack_path_ok(tmp_path):
    assert upgrade._safe_path(tmp_path, "mods/a.jar") == tmp_path / "mods" / "a.jar"


def test_read_index(tmp_path):
    pack = tmp_path / "p.mrpack"
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr("modrinth.index.json", json.dumps({"dependencies": {"minecraft": "26.3"}}))
    assert upgrade.read_index(pack)["dependencies"]["minecraft"] == "26.3"
    bad = tmp_path / "bad.mrpack"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("other.txt", "x")
    with pytest.raises(core.Fail):
        upgrade.read_index(bad)


def test_upgrade_refuses_missing_mods_and_downgrades(make_server):
    s = make_server()
    p = upgrade.UpgradePlan(s, "26.4", 25, "0.19.5", rows=[(type("E", (), {"title": "Old Mod"})(), None)])
    with pytest.raises(core.Fail, match="Old Mod"):
        upgrade.apply(p)
    p2 = upgrade.UpgradePlan(s, "26.1", 25, None, downgrade=True)
    with pytest.raises(core.Fail, match="older version"):
        upgrade.apply(p2)


# ---------- agent ----------
from mcctl import agent  # noqa: E402


def test_schedule_parsing():
    assert agent.parse_every("6h") == 21600 and agent.parse_every("1d") == 86400
    assert agent.parse_at("5:00") == "05:00"
    with pytest.raises(core.Fail):
        agent.parse_every("5m")      # too frequent
    with pytest.raises(core.Fail):
        agent.parse_at("25:00")


def test_agent_respects_ingame_stop(make_server, monkeypatch):
    s = make_server()
    s.state_dir.mkdir()
    (s.state_dir / "exit").write_text("0")
    s.update(desired="running")
    started = []
    monkeypatch.setattr(agent.servers, "start", lambda srv, **k: started.append(srv.name))
    agent.tick({})
    assert s.inst.desired == "stopped" and not started


def test_agent_keep_alive_restarts_then_gives_up(make_server, monkeypatch):
    s = make_server(keep_alive=True)
    s.state_dir.mkdir()
    (s.state_dir / "exit").write_text("1")
    s.update(desired="running")
    started = []
    monkeypatch.setattr(agent.servers, "start", lambda srv, **k: started.append(srv.name))
    monkeypatch.setattr(agent, "notify", lambda *a: None)
    state, now = {}, 1_000_000.0
    for i in range(6):
        (s.state_dir / "started").write_text(str(now + i))   # each restart = a new run that crashes again
        state = agent.tick(state, now=now + i * 60)
    assert len(started) == agent.MAX_CRASHES                  # then it stops trying
    assert state["servers"][s.name]["gave_up"]


def test_agent_restarts_after_reboot_only_with_keep_alive(make_server, monkeypatch):
    s = make_server(keep_alive=True)
    s.update(desired="running")                                # no exit file: Mac lost power
    started = []
    monkeypatch.setattr(agent.servers, "start", lambda srv, **k: started.append(srv.name))
    agent.tick({}, first=True)
    assert started == [s.name]


# ---------- apply: the real backup / file swap / bookkeeping, with only the network stubbed ----------
def _server_with_world_and_mods(make_server):
    s = make_server("pytest-apply", mc_version="1.21.1", java_major=21, loader_version="0.16.0")
    (s.dir / "world").mkdir()
    (s.dir / "world" / "level.dat").write_bytes(b"world data")
    (s.dir / "server.jar").write_text("jar 1.21.1")
    s.mods_dir.mkdir(exist_ok=True)
    (s.mods_dir / "old.jar").write_text("old mod")
    (s.mods_dir / "gone.jar").write_text("mod with no build")
    return s


def _stub_network(monkeypatch, seen):
    from mcctl import mods, provision

    def install_server_files(dest, target, loader, loader_version):
        (dest / "server.jar").write_text(f"jar {target}")
        return dest

    def fetch_version(v, folder):                          # the upgrade downloads into a staging folder first
        (Path(folder) / v["filename"]).write_text("new mod")
        return v["filename"]

    monkeypatch.setattr(provision, "install_server_files", install_server_files)
    monkeypatch.setattr(provision, "ensure_java", lambda major: seen.update(java=major))
    monkeypatch.setattr(mods, "fetch_version", fetch_version)
    monkeypatch.setattr(mods, "sync", lambda s: ({}, []))


def _entry(filename, title):
    return type("E", (), {"title": title, "filename": filename, "version_number": "1", "slug": title, "project_id": title})()


@pytest.mark.parametrize("target,downgrade", [("1.21.4", False), ("1.20.4", True)])
def test_apply_changes_version_both_ways_after_a_verified_backup(make_server, monkeypatch, target, downgrade):
    s = _server_with_world_and_mods(make_server)
    seen = {}
    _stub_network(monkeypatch, seen)
    rows = [(_entry("old.jar", "Old"), {"filename": "new.jar", "version_number": "2"}), (_entry("gone.jar", "Gone"), None)]
    p = upgrade.UpgradePlan(s, target, 21 if downgrade else 22, "0.17.0", rows=rows, downgrade=downgrade)
    upgrade.apply(p, drop_missing=True, allow_downgrade=downgrade)

    inst = core.Server("pytest-apply").inst
    assert (inst.mc_version, inst.loader_version, inst.java_major) == (target, "0.17.0", p.java_major)
    assert (s.dir / "server.jar").read_text() == f"jar {target}" and seen["java"] == p.java_major
    assert (s.mods_dir / "new.jar").exists() and not (s.mods_dir / "old.jar").exists() and not (s.mods_dir / "gone.jar").exists()
    assert (s.dir / "world" / "level.dat").read_bytes() == b"world data"                    # the world is never touched
    import zipfile
    zips = list(s.backups_dir.glob("pre-upgrade-1.21.1-*.zip"))
    assert len(zips) == 1 and "world/level.dat" in zipfile.ZipFile(zips[0]).namelist()      # backup of the OLD state
    kept = list(s.backups_dir.glob("mods-1.21.1-*"))
    assert len(kept) == 1 and (kept[0] / "old.jar").exists() and (kept[0] / "gone.jar").exists()


def test_apply_changes_nothing_when_the_backup_does_not_verify(make_server, monkeypatch):
    from mcctl import backups
    s = _server_with_world_and_mods(make_server)
    _stub_network(monkeypatch, {})
    monkeypatch.setattr(backups, "status", lambda made: "corrupt")
    p = upgrade.UpgradePlan(s, "1.21.4", 22, "0.17.0")
    with pytest.raises(core.Fail, match="backup failed verification"):
        upgrade.apply(p)
    assert core.Server("pytest-apply").inst.mc_version == "1.21.1"
    assert (s.dir / "server.jar").read_text() == "jar 1.21.1" and (s.mods_dir / "old.jar").exists()


def test_apply_refuses_a_running_server(make_server, monkeypatch):
    s = _server_with_world_and_mods(make_server)
    _stub_network(monkeypatch, {})
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(core.Fail):
        upgrade.apply(upgrade.UpgradePlan(s, "1.21.4", 22, "0.17.0"))
    assert core.Server("pytest-apply").inst.mc_version == "1.21.1"


def _untouched(s):
    assert core.Server("pytest-apply").inst.mc_version == "1.21.1"
    assert (s.dir / "server.jar").read_text() == "jar 1.21.1"
    assert sorted(p.name for p in s.mods_dir.iterdir()) == ["gone.jar", "old.jar"]
    assert not list(s.dir.glob(".tmp*"))                                                  # the staging folder is gone too


def test_a_mod_that_cannot_be_downloaded_leaves_the_server_exactly_as_it_was(make_server, monkeypatch):
    from mcctl import mods
    s = _server_with_world_and_mods(make_server)
    _stub_network(monkeypatch, {})
    monkeypatch.setattr(mods, "fetch_version", lambda v, folder: (_ for _ in ()).throw(core.Fail("Checksum mismatch downloading new.jar")))
    rows = [(_entry("old.jar", "Old"), {"filename": "new.jar", "version_number": "2"})]
    with pytest.raises(core.Fail, match="Checksum mismatch"):
        upgrade.apply(upgrade.UpgradePlan(s, "1.21.4", 22, "0.17.0", rows=rows))
    _untouched(s)                                                                         # no new server jar with the old config


def test_a_java_download_that_fails_leaves_the_server_exactly_as_it_was(make_server, monkeypatch):
    from mcctl import provision
    s = _server_with_world_and_mods(make_server)
    _stub_network(monkeypatch, {})
    monkeypatch.setattr(provision, "ensure_java", lambda major: (_ for _ in ()).throw(core.Fail("Download failed for jre.tar.gz")))
    with pytest.raises(core.Fail, match="Download failed"):
        upgrade.apply(upgrade.UpgradePlan(s, "1.21.4", 22, "0.17.0", rows=[(_entry("old.jar", "Old"), {"filename": "new.jar", "version_number": "2"})]))
    _untouched(s)


def test_a_mod_file_name_that_climbs_out_of_the_folder_is_refused(make_server, monkeypatch, tmp_path):
    from mcctl import mods
    s = _server_with_world_and_mods(make_server)
    monkeypatch.setattr(mods, "download", lambda *a, **k: pytest.fail("downloaded to an unsafe path"))
    for bad in ("../../escape.jar", "..", "sub/dir.jar", "a\\b.jar", ""):
        v = {"files": [{"primary": True, "filename": bad, "url": "https://x/y", "hashes": {"sha1": "0" * 40}}]}
        with pytest.raises(core.Fail, match="unsafe mod file name"):
            mods.fetch_version(v, s.mods_dir)
    assert not (s.dir.parent / "escape.jar").exists()



# ---------- modpacks for every loader ----------
@pytest.mark.parametrize("deps,expected", [
    ({"minecraft": "26.3", "fabric-loader": "0.19.2"}, ("fabric", "0.19.2")),
    ({"minecraft": "26.3", "quilt-loader": "0.30.0"}, ("quilt", "0.30.0")),
    ({"minecraft": "26.3", "neoforge": "21.4.5"}, ("neoforge", "21.4.5")),
    ({"minecraft": "26.3", "forge": "47.2.0"}, ("forge", "47.2.0")),
    ({"minecraft": "26.3", "fabric-loader": ""}, ("fabric", None)),
    ({"minecraft": "26.3"}, None), ({}, None), (None, None)])
def test_pack_loader_is_read_from_the_dependencies(deps, expected):
    assert loaders.pack_loader(deps) == expected


def test_modrinth_loader_names_for_packs():
    assert loaders.pack_loader_names() == ["fabric", "quilt", "neoforge", "forge"]


def make_pack(path, deps, files=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("modrinth.index.json", json.dumps({"name": "Test pack", "dependencies": deps, "files": list(files)}))
        z.writestr("overrides/config/x.toml", "a = 1\n")
    return path


@pytest.mark.parametrize("dep,loader", [("fabric-loader", "fabric"), ("quilt-loader", "quilt"), ("neoforge", "neoforge"), ("forge", "forge")])
def test_a_pack_for_any_loader_creates_a_server_with_that_loader(tmp_path, monkeypatch, dep, loader):
    from mcctl import servers
    made = []

    def fake_create(name, version, ldr, port, ram, offline, whitelist, starter_mods=True, loader_version=None, **kw):
        made.append((name, version, ldr, loader_version, starter_mods))
        d = core.SERVERS / name
        d.mkdir(parents=True)
        (d / "instance.json").write_text(json.dumps({"name": name, "mc_version": version, "loader": ldr, "java_major": 25, "port": 25570}))
        return core.Server(name)

    monkeypatch.setattr(servers, "create", fake_create)
    monkeypatch.setattr(mods, "sync", lambda s: ({}, []))
    pack = make_pack(tmp_path / "p.mrpack", {"minecraft": "26.3", dep: "1.2.3"})
    s = upgrade.create_from_mrpack("fromPack".lower(), str(pack))
    assert made == [("frompack", "26.3", loader, "1.2.3", False)]
    assert (s.dir / "config" / "x.toml").read_text() == "a = 1\n"                    # the pack's overrides were applied


def test_a_pack_with_no_known_loader_is_refused(tmp_path):
    pack = make_pack(tmp_path / "p.mrpack", {"minecraft": "26.3", "some-other-loader": "1"})
    with pytest.raises(core.Fail, match="Fabric, Quilt, NeoForge or Forge"):
        upgrade.create_from_mrpack("x", str(pack))
    pack2 = make_pack(tmp_path / "q.mrpack", {"fabric-loader": "0.19"})                # no minecraft version either
    with pytest.raises(core.Fail):
        upgrade.create_from_mrpack("x", str(pack2))

