"""Mod lockfile logic with Modrinth calls faked out."""
from mcctl import core, mods


def fake_http(table):
    def http(url, data=None):
        for key, value in table.items():
            if key in url:
                return value(data) if callable(value) else value
        raise AssertionError(f"unexpected request {url}")
    return http


def test_sync_tracks_modrinth_and_manual_jars(make_server, monkeypatch):
    s = make_server()
    s.mods_dir.mkdir()
    (s.mods_dir / "known.jar").write_bytes(b"known")
    (s.mods_dir / "custom.jar").write_bytes(b"custom")
    known_sha = core.sha1(s.mods_dir / "known.jar")
    monkeypatch.setattr(mods, "http", fake_http({
        "/version_files": lambda data: {known_sha: {"id": "v1", "project_id": "p1", "version_number": "1.0"}},
        "/projects?": [{"id": "p1", "slug": "known", "title": "Known Mod", "client_side": "optional",
                        "server_side": "required"}],
    }))
    entries, manual = mods.sync(s)
    assert entries["p1"].slug == "known" and entries["p1"].filename == "known.jar"
    assert manual == ["custom.jar"]
    # second sync uses the lockfile without asking Modrinth again for known jars
    monkeypatch.setattr(mods, "http", fake_http({"/version_files": {}, "/projects?": []}))
    entries2, _ = mods.sync(s)
    assert entries2["p1"].version_number == "1.0"


def test_pin_survives_resync(make_server, monkeypatch):
    s = make_server()
    s.mods_dir.mkdir()
    (s.mods_dir / "a.jar").write_bytes(b"a")
    sha = core.sha1(s.mods_dir / "a.jar")
    monkeypatch.setattr(mods, "http", fake_http({
        "/version_files": lambda d: {sha: {"id": "v", "project_id": "pa", "version_number": "2"}},
        "/projects?": [{"id": "pa", "slug": "a", "title": "A"}],
    }))
    mods.sync(s)
    mods.pin(s, "a")
    entries, _ = mods.sync(s)
    assert entries["pa"].pinned


def test_vanilla_server_refuses_mods(make_server):
    s = make_server(loader="vanilla")
    try:
        mods.sync(s)
    except core.Fail as e:
        assert "vanilla" in str(e)
    else:
        raise AssertionError("expected Fail")


def test_update_skips_incompatible_loader_and_installs_new_dependencies(make_server, monkeypatch):
    import json
    from test_modmeta import jar
    s = make_server(loader_version="0.19.5")
    s.mods_dir.mkdir()
    old_bad = jar({"fabric.mod.json": json.dumps({"id": "fastnoise", "version": "1.1.1"})})
    old_good = jar({"fabric.mod.json": json.dumps({"id": "helper", "version": "1.0.0"})})
    (s.mods_dir / "fastnoise-1.1.1.jar").write_bytes(old_bad)
    (s.mods_dir / "helper-1.0.0.jar").write_bytes(old_good)
    new_bad = jar({"fabric.mod.json": json.dumps({"id": "fastnoise", "version": "1.1.3", "depends": {"fabricloader": ">=0.20.1"}})})
    new_good = jar({"fabric.mod.json": json.dumps({"id": "helper", "version": "2.0.0", "depends": {"newdep": "*"}})})
    dep_jar = jar({"fabric.mod.json": json.dumps({"id": "newdep", "version": "1.0.0"})})
    sha_old_bad = core.sha1(s.mods_dir / "fastnoise-1.1.1.jar")
    sha_old_good = core.sha1(s.mods_dir / "helper-1.0.0.jar")
    sha_new_bad = core.sha1_bytes(new_bad) if hasattr(core, "sha1_bytes") else __import__("hashlib").sha1(new_bad).hexdigest()
    sha_new_good = __import__("hashlib").sha1(new_good).hexdigest()
    sha_dep = __import__("hashlib").sha1(dep_jar).hexdigest()

    blobs = {"https://cdn/fn-1.1.3.jar": new_bad, "https://cdn/h-2.0.0.jar": new_good, "https://cdn/dep-1.0.jar": dep_jar}
    monkeypatch.setattr(mods, "http", fake_http({
        "/version_files/update": {
            sha_old_bad: {"id": "v_bad", "version_number": "1.1.3", "dependencies": [],
                          "files": [{"primary": True, "filename": "fastnoise-1.1.3.jar", "url": "https://cdn/fn-1.1.3.jar", "hashes": {"sha1": sha_new_bad}}]},
            sha_old_good: {"id": "v_good", "version_number": "2.0.0", "dependencies": [{"dependency_type": "required", "project_id": "pdep"}],
                           "files": [{"primary": True, "filename": "helper-2.0.0.jar", "url": "https://cdn/h-2.0.0.jar", "hashes": {"sha1": sha_new_good}}]},
        },
        "/version_files": {
            sha_old_bad: {"id": "v_ob", "project_id": "pbad", "version_number": "1.1.1"},
            sha_old_good: {"id": "v_og", "project_id": "pgood", "version_number": "1.0.0"},
            sha_new_good: {"id": "v_good", "project_id": "pgood", "version_number": "2.0.0"},
            sha_dep: {"id": "v_dep", "project_id": "pdep", "version_number": "1.0.0"},
        },
        "/projects?": [
            {"id": "pbad", "slug": "fastnoise", "title": "Fast Noise"},
            {"id": "pgood", "slug": "helper", "title": "Helper"},
            {"id": "pdep", "slug": "newdep", "title": "NewDep"},
        ],
        "/project/pdep/version": [{"id": "v_dep", "version_type": "release", "version_number": "1.0.0", "dependencies": [],
                                   "files": [{"primary": True, "filename": "newdep-1.0.0.jar", "url": "https://cdn/dep-1.0.jar", "hashes": {"sha1": sha_dep}}]}],
        "/project/pdep": {"id": "pdep", "slug": "newdep", "title": "NewDep", "server_side": "required", "client_side": "optional"},
    }))
    monkeypatch.setattr(mods, "download", lambda url, dest, sha1_expected=None: (__import__("pathlib").Path(dest).write_bytes(blobs[url]) or __import__("pathlib").Path(dest)))

    count = mods.update(s)
    assert count == 1
    assert (s.mods_dir / "fastnoise-1.1.1.jar").exists() and not (s.mods_dir / "fastnoise-1.1.3.jar").exists()
    assert (s.mods_dir / "helper-2.0.0.jar").exists() and not (s.mods_dir / "helper-1.0.0.jar").exists()
    assert (s.mods_dir / "newdep-1.0.0.jar").exists()


def test_add_falls_back_to_compatible_version_when_newest_requires_newer_loader(make_server, monkeypatch):
    import json
    from pathlib import Path
    from test_modmeta import jar
    s = make_server(loader_version="0.19.5")
    too_new = jar({"fabric.mod.json": json.dumps({"id": "cool", "version": "2.0", "depends": {"fabricloader": ">=0.20.1"}})})
    compat = jar({"fabric.mod.json": json.dumps({"id": "cool", "version": "1.5", "depends": {"fabricloader": ">=0.15.0"}})})
    sha_new = __import__("hashlib").sha1(too_new).hexdigest()
    sha_old = __import__("hashlib").sha1(compat).hexdigest()
    versions = [
        {"id": "v2", "version_type": "release", "version_number": "2.0", "dependencies": [],
         "files": [{"primary": True, "filename": "cool-2.0.jar", "url": "https://cdn/cool-2.0.jar", "hashes": {"sha1": sha_new}}]},
        {"id": "v1", "version_type": "release", "version_number": "1.5", "dependencies": [],
         "files": [{"primary": True, "filename": "cool-1.5.jar", "url": "https://cdn/cool-1.5.jar", "hashes": {"sha1": sha_old}}]},
    ]
    blobs = {"https://cdn/cool-2.0.jar": too_new, "https://cdn/cool-1.5.jar": compat}
    monkeypatch.setattr(mods, "http", fake_http({
        "/version_files": {sha_old: {"id": "v1", "project_id": "pcool", "version_number": "1.5"}},
        "/projects?": [{"id": "pcool", "slug": "cool", "title": "Cool"}],
        "/project/pcool/version": versions,
        "/project/cool": {"id": "pcool", "slug": "cool", "title": "Cool", "server_side": "required", "client_side": "optional"},
    }))
    monkeypatch.setattr(mods, "download", lambda url, dest, sha1_expected=None: (Path(dest).write_bytes(blobs[url]) or Path(dest)))
    mods.add(s, ["cool"])
    assert (s.mods_dir / "cool-1.5.jar").exists() and not (s.mods_dir / "cool-2.0.jar").exists()


def test_mark_good_and_rollback_good_restores_working_mods(make_server):
    import json
    from test_modmeta import jar
    s = make_server()
    s.mods_dir.mkdir()
    good_jar = jar({"fabric.mod.json": json.dumps({"id": "good", "version": "1.0"})})
    (s.mods_dir / "good-1.0.jar").write_bytes(good_jar)
    assert mods.mark_good(s) is not None
    assert mods.has_good(s)
    # Break mods/ with a bad jar and overwrite snapshots
    (s.mods_dir / "good-1.0.jar").unlink()
    (s.mods_dir / "broken-1.0.jar").write_bytes(b"broken")
    mods.rollback(s, "good")
    assert (s.mods_dir / "good-1.0.jar").exists() and not (s.mods_dir / "broken-1.0.jar").exists()
