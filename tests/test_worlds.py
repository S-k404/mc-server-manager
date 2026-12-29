"""NBT reading, world version checks, `mc world list/new/duplicate/export --singleplayer/import`. Level files are built by hand."""
import gzip
import json
import struct
import zipfile

import pytest
from typer.testing import CliRunner

from mcctl import backups, core, nbt, worlds
from mcctl.cli import app
from mcctl.core import Fail


# ---------- a tiny NBT writer (the code under test only reads) ----------
class Long(int):
    pass


class Str(str):
    pass


def tag_of(v):
    return 4 if isinstance(v, Long) else 3 if isinstance(v, int) else 8 if isinstance(v, str) else 10 if isinstance(v, dict) else 9


def put(v):
    if isinstance(v, Long):
        return struct.pack(">q", v)
    if isinstance(v, int):
        return struct.pack(">i", v)
    if isinstance(v, str):
        raw = v.encode()
        return struct.pack(">H", len(raw)) + raw
    if isinstance(v, dict):
        return b"".join(bytes([tag_of(x)]) + put(k) + put(x) for k, x in v.items()) + b"\x00"
    if isinstance(v, list):
        return bytes([tag_of(v[0]) if v else 0]) + struct.pack(">i", len(v)) + b"".join(put(x) for x in v)
    raise TypeError(v)


def level_bytes(name="Survival", data_version=4000, version="26.3", seed=1234, played_ms=1_760_000_000_000):
    data = {"LevelName": name, "DataVersion": data_version, "LastPlayed": Long(played_ms),
            "Version": {"Name": version, "Id": data_version}, "WorldGenSettings": {"seed": Long(seed)}}
    return gzip.compress(b"\x0a" + put("") + put({"Data": data}))


def make_world(folder, **kw):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "level.dat").write_bytes(level_bytes(**kw))
    (folder / "region").mkdir(exist_ok=True)
    (folder / "region" / "r.0.0.mca").write_bytes(b"x" * 100)
    return folder


def put_server_jar(s, world_version=4000):
    with zipfile.ZipFile(s.dir / "server.jar", "w") as z:
        z.writestr("version.json", json.dumps({"id": "26.3", "world_version": world_version}))


# ---------- nbt ----------
def test_a_level_dat_is_read():
    root = nbt.load_bytes(level_bytes())
    assert root["Data"]["LevelName"] == "Survival" and root["Data"]["DataVersion"] == 4000
    assert root["Data"]["WorldGenSettings"]["seed"] == 1234


def test_plain_uncompressed_nbt_is_read_too():
    raw = b"\x0a" + put("") + put({"a": 7})
    assert nbt.load_bytes(raw) == {"a": 7}


@pytest.mark.parametrize("raw", [
    b"", b"\x01\x00\x00", b"\x0a\x00\x00\x03\x00\x01x\x00\x00",                        # empty, not a compound, cut short
    b"\x0a\x00\x00" + (b"\x0a\x00\x01a" * 200),                                       # compounds nested far too deep
    b"\x0a\x00\x00\x09\x00\x01l\x03\x7f\xff\xff\xff",                                   # a list that claims 2 billion ints
    b"\x0a\x00\x00\x07\x00\x01b\x7f\xff\xff\xff",                                       # a byte array that claims 2 billion bytes
    b"\x0a\x00\x00\x63\x00\x01x\x00",                                                   # a tag type that does not exist
    gzip.compress(b"not nbt at all"), b"\x1f\x8b\x08\x00 broken gzip"])
def test_hostile_or_broken_files_raise_nbt_error_and_nothing_else(raw):
    with pytest.raises(nbt.NbtError):
        nbt.load_bytes(raw)


def test_a_gzip_bomb_is_refused_without_unpacking_it():
    bomb = gzip.compress(b"\x0a\x00\x00" + b"\x00" * (nbt.MAX_BYTES + 10))
    assert len(bomb) < 20_000
    with pytest.raises(nbt.NbtError):
        nbt.load_bytes(bomb)


def test_millions_of_tiny_values_are_refused():
    body = b"\x0a\x00\x00\x09\x00\x01l\x0a" + struct.pack(">i", 600_000) + b"\x00" * 600_000 + b"\x00"
    with pytest.raises(nbt.NbtError):
        nbt.load_bytes(body)


def test_load_file_reports_a_missing_file_as_nbt_error(tmp_path):
    with pytest.raises(nbt.NbtError):
        nbt.load_file(tmp_path / "nope.dat")


def test_read_level_gives_the_facts_and_none_for_rubbish(tmp_path):
    make_world(tmp_path / "w", name="Mine", seed=-99, played_ms=1_700_000_000_000)
    info = worlds.read_level(tmp_path / "w" / "level.dat")
    assert info == {"name": "Mine", "data_version": 4000, "version": "26.3", "seed": -99, "last_played": 1_700_000_000.0}
    (tmp_path / "bad.dat").write_bytes(b"junk")
    assert worlds.read_level(tmp_path / "bad.dat") is None and worlds.read_level(tmp_path / "missing.dat") is None


def test_read_level_in_zip(tmp_path):
    z = tmp_path / "w.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("world/level.dat", level_bytes(name="Zipped"))
    assert worlds.read_level_in_zip(z)["name"] == "Zipped"
    assert worlds.read_level_in_zip(tmp_path / "not.zip") is None


# ---------- the server's data version and the check ----------
def test_the_server_data_version_comes_from_its_jar_and_the_highest_wins(make_server):
    s = make_server("a")
    assert worlds.server_data_version(s) is None
    put_server_jar(s, 3900)
    (s.dir / ".fabric" / "server" / "x").mkdir(parents=True)
    with zipfile.ZipFile(s.dir / ".fabric" / "server" / "x" / "server.jar", "w") as z:
        z.writestr("version.json", json.dumps({"world_version": 4100}))
    (s.dir / "broken.jar").write_bytes(b"not a zip")
    assert worlds.server_data_version(s) == 4100


def test_newer_older_same_and_unknown(make_server):
    s = make_server("a")
    put_server_jar(s, 4000)
    mk = lambda v: {"data_version": v, "version": "x"}                                  # noqa: E731
    assert worlds.check_version(s, mk(4001))[0] == "newer" and "mc upgrade" in worlds.check_version(s, mk(4001))[1]
    assert worlds.check_version(s, mk(3000))[0] == "older" and worlds.check_version(s, mk(4000))[0] == "same"
    assert worlds.check_version(s, {})[0] == "unknown" and worlds.check_version(s, None)[0] == "unknown"
    (s.dir / "server.jar").unlink()
    assert worlds.check_version(s, mk(9999))[0] == "unknown"                           # no jar to compare with: never block


def test_importing_a_newer_world_is_refused_and_nothing_changes(make_server, tmp_path):
    s = make_server("a")
    put_server_jar(s, 4000)
    make_world(s.dir / "world", name="Mine", data_version=4000)
    incoming = make_world(tmp_path / "friend-world", name="Future", data_version=4500, version="27.1")
    with pytest.raises(Fail) as e:
        backups.world_import(s, incoming)
    assert "27.1" in str(e.value) and "newer" in str(e.value)
    assert worlds.read_level(s.dir / "world" / "level.dat")["name"] == "Mine"          # the world on the server was not touched
    assert not (s.backups_dir / ".import-tmp").exists()                                  # and no half-unpacked copy is left


def test_importing_an_older_or_equal_world_works(make_server, tmp_path):
    s = make_server("a")
    put_server_jar(s, 4000)
    make_world(s.dir / "world", name="Mine")
    incoming = make_world(tmp_path / "old-world", name="Old", data_version=3500, version="1.21")
    backups.world_import(s, incoming)
    assert worlds.read_level(s.dir / "world" / "level.dat")["name"] == "Old"
    assert list(s.backups_dir.glob("world-before-import-*"))                             # the previous one was kept


def test_restoring_a_world_from_a_newer_game_is_refused_too(make_server):
    s = make_server("a")
    put_server_jar(s, 4000)
    make_world(s.dir / "world", name="Mine")
    s.backups_dir.mkdir(parents=True)
    with zipfile.ZipFile(s.backups_dir / "world-future.zip", "w") as z:
        z.writestr("world/level.dat", level_bytes(data_version=4500, version="27.1"))
    with pytest.raises(Fail):
        backups.restore(s, "1")
    assert worlds.read_level(s.dir / "world" / "level.dat")["name"] == "Mine"


# ---------- listing ----------
def test_list_shows_the_current_world_what_was_put_aside_and_the_backups(make_server):
    s = make_server("a")
    make_world(s.dir / "world", name="Mine", seed=7)
    make_world(s.backups_dir / "world-before-import-20261001-120000", name="Before")
    with zipfile.ZipFile(s.backups_dir / "world-20261002-100000.zip", "w") as z:
        z.writestr("world/level.dat", level_bytes(name="Zipped", version="26.2"))
    rows = worlds.list_worlds(s)
    assert sorted(r.kind for r in rows) == ["aside", "backup", "current"]
    by_kind = {r.kind: r for r in rows}
    assert rows[0].kind == "current" and rows[0].level["seed"] == 7 and "seed 7" in worlds.format_row(rows[0])
    listed = [p.name for p in backups.list_backups(s)]                                   # restore numbers are the ones `mc backup list` shows
    for kind in ("aside", "backup"):
        assert by_kind[kind].command == f"mc -s a backup restore {listed.index(by_kind[kind].name) + 1}"
    assert by_kind["aside"].level["name"] == "Before" and "26.2" in worlds.format_row(by_kind["backup"])
    out = CliRunner().invoke(app, ["-s", "a", "world", "list"]).output
    assert "now" in out and "put aside" in out and "backup" in out


def test_list_for_a_server_without_a_world(make_server):
    make_server("a")
    assert "no world yet" in CliRunner().invoke(app, ["-s", "a", "world", "list"]).output


# ---------- a new world ----------
def test_a_new_world_puts_the_old_one_aside_and_sets_the_properties(make_server):
    s = make_server("a")
    make_world(s.dir / "world", name="Mine")
    worlds.new_world(s, seed="my seed", kind="flat")
    assert not (s.dir / "world").exists() and list(s.backups_dir.glob("world-before-new-world-*"))
    assert s.prop("level-seed") == "my seed" and s.prop("level-type") == "minecraft:flat"


def test_a_new_world_can_have_a_new_folder_name(make_server):
    s = make_server("a")
    worlds.new_world(s, kind="amplified", name="second world")
    assert s.prop("level-name") == "second world" and s.prop("level-seed") == ""


@pytest.mark.parametrize("seed,kind,name", [("bad\nseed=1", "normal", None), ("x" * 80, "normal", None), ("a\\u0041", "normal", None),
                                            ("ok", "swamp", None), ("ok", "normal", "../escape"), ("ok", "normal", "")])
def test_bad_input_for_a_new_world_is_refused_before_anything_moves(make_server, seed, kind, name):
    s = make_server("a")
    make_world(s.dir / "world")
    with pytest.raises(Fail):
        worlds.new_world(s, seed, kind, name)
    assert (s.dir / "world" / "level.dat").exists() and not s.prop("level-seed")


def test_a_new_world_needs_the_server_stopped(make_server, monkeypatch):
    s = make_server("a")
    make_world(s.dir / "world")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(Fail):
        worlds.new_world(s)
    assert (s.dir / "world").exists()


def test_world_new_command(make_server):
    s = make_server("a")
    make_world(s.dir / "world")
    r = CliRunner().invoke(app, ["-s", "a", "world", "new", "--seed", "42", "--type", "large_biomes"])
    assert r.exit_code == 0 and s.prop("level-seed") == "42" and s.prop("level-type") == "minecraft:large_biomes"


def test_world_duplicate_makes_a_new_server_with_the_world(make_server):
    s = make_server("a")
    make_world(s.dir / "world", name="Mine")
    r = CliRunner().invoke(app, ["-s", "a", "world", "duplicate", "copy", "--port", "25777"])
    assert r.exit_code == 0, r.output
    assert worlds.read_level(core.SERVERS / "copy" / "world" / "level.dat")["name"] == "Mine"
    assert (s.dir / "world" / "level.dat").exists()                                      # the original still has it


# ---------- singleplayer saves ----------
def fake_home(tmp_path, mac=False):
    base = tmp_path / ("Library/Application Support" if mac else ".local/share")
    own = tmp_path / ("Library/Application Support/minecraft/saves" if mac else ".minecraft/saves")
    make_world(own / "My Island", name="My Island", version="26.3", played_ms=1_760_000_000_000)
    make_world(own / "Old Save", name="Old Save", version="1.20", played_ms=1_600_000_000_000)
    (own / "not a world").mkdir()
    make_world(base / "PrismLauncher/instances/Pack One/minecraft/saves/Modded", name="Modded", played_ms=1_770_000_000_000)
    return tmp_path


@pytest.mark.parametrize("mac", [False, True])
def test_singleplayer_saves_from_the_launcher_and_prism(tmp_path, monkeypatch, mac):
    monkeypatch.setattr(worlds.sys, "platform", "darwin" if mac else "linux")
    home = fake_home(tmp_path, mac)
    saves = worlds.singleplayer_saves(home)
    assert [s.name for s in saves] == ["Modded", "My Island", "Old Save"]               # newest played first
    assert saves[0].source == "Prism: Pack One" and saves[1].source == "Minecraft" and saves[1].version == "26.3"


def test_picking_a_singleplayer_world_imports_it(make_server, tmp_path, monkeypatch):
    monkeypatch.setattr(worlds.sys, "platform", "linux")
    monkeypatch.setattr(worlds.Path, "home", classmethod(lambda cls: fake_home(tmp_path)))
    s = make_server("a")
    put_server_jar(s, 4000)
    make_world(s.dir / "world", name="Mine")
    r = CliRunner().invoke(app, ["-s", "a", "world", "import"], input="2\n")
    assert r.exit_code == 0, r.output
    assert "My Island" in r.output and worlds.read_level(s.dir / "world" / "level.dat")["name"] == "My Island"
    assert CliRunner().invoke(app, ["-s", "a", "world", "import"], input="9\n").exit_code != 0


def test_no_singleplayer_worlds_says_so(make_server, tmp_path, monkeypatch):
    monkeypatch.setattr(worlds.Path, "home", classmethod(lambda cls: tmp_path))
    make_server("a")
    r = CliRunner().invoke(app, ["-s", "a", "world", "import"])
    assert r.exit_code != 0 and "mc world import PATH" in str(r.exception)


def test_export_to_singleplayer_never_overwrites(make_server, tmp_path):
    s = make_server("a")
    make_world(s.dir / "world", name="Mine")
    (s.dir / "world" / "session.lock").write_text("x")
    saves = tmp_path / "saves"
    first = worlds.export_singleplayer(s, saves)
    second = worlds.export_singleplayer(s, saves)
    assert first.name == "world" and second.name == "world (2)" and (first / "level.dat").exists()
    assert not (first / "session.lock").exists()


def test_export_to_singleplayer_puts_paper_dimensions_back(make_server, tmp_path):
    s = make_server("p", loader="paper")
    make_world(s.dir / "world", name="Mine")
    (s.dir / "world_nether" / "DIM-1" / "region").mkdir(parents=True)
    (s.dir / "world_nether" / "DIM-1" / "region" / "r.0.0.mca").write_bytes(b"n")
    (s.dir / "world_the_end" / "DIM1" / "region").mkdir(parents=True)
    (s.dir / "world_the_end" / "DIM1" / "region" / "r.0.0.mca").write_bytes(b"e")
    out = worlds.export_singleplayer(s, tmp_path / "saves")
    assert (out / "DIM-1" / "region" / "r.0.0.mca").read_bytes() == b"n" and (out / "DIM1" / "region" / "r.0.0.mca").read_bytes() == b"e"


def test_export_to_singleplayer_needs_a_stopped_server_and_a_world(make_server, tmp_path, monkeypatch):
    s = make_server("a")
    with pytest.raises(Fail):
        worlds.export_singleplayer(s, tmp_path / "saves")                               # no world yet
    make_world(s.dir / "world")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(Fail):
        worlds.export_singleplayer(s, tmp_path / "saves")


# ---------- world compaction tests ----------
def make_fragmented_mca(path):
    """Create a mock 7-sector Anvil .mca file with 2 chunks and 3 dead sectors in between."""
    locs = bytearray(4096)
    times = bytearray(4096)

    # Chunk 0 at sector 2, 1 sector
    locs[0:4] = bytes([0, 0, 2, 1])
    times[0:4] = bytes([0, 0, 0, 10])

    # Chunk 1 at sector 6, 1 sector (sectors 3, 4, 5 are dead gaps)
    locs[4:8] = bytes([0, 0, 6, 1])
    times[4:8] = bytes([0, 0, 0, 20])

    c0_body = b"chunk0data"
    c0 = struct.pack(">IB", 1 + len(c0_body), 2) + c0_body
    c0_pad = c0 + b"\x00" * (4096 - len(c0))

    gap = b"\x00" * (3 * 4096)

    c1_body = b"chunk1payload!"
    c1 = struct.pack(">IB", 1 + len(c1_body), 2) + c1_body
    c1_pad = c1 + b"\x00" * (4096 - len(c1))

    raw = bytes(locs) + bytes(times) + c0_pad + gap + c1_pad
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


def test_compact_region_file_reduces_fragmented_mca(tmp_path):
    mca_path = make_fragmented_mca(tmp_path / "r.0.0.mca")
    orig_size = mca_path.stat().st_size
    assert orig_size == 7 * 4096

    orig, new, count = worlds.compact_region_file(mca_path, dry_run=False)
    assert orig == 7 * 4096
    assert new == 4 * 4096
    assert count == 2
    assert mca_path.stat().st_size == 4 * 4096

    # Verify chunk locations in new header
    data = mca_path.read_bytes()
    loc0 = data[0:4]
    loc1 = data[4:8]
    assert loc0 == bytes([0, 0, 2, 1])
    assert loc1 == bytes([0, 0, 3, 1])  # Moved from sector 6 to sector 3

    # Verify chunk data intact
    c0_read = data[2 * 4096 : 2 * 4096 + 15]
    assert b"chunk0data" in c0_read
    c1_read = data[3 * 4096 : 3 * 4096 + 19]
    assert b"chunk1payload!" in c1_read


def test_compact_region_file_dry_run_does_not_modify(tmp_path):
    mca_path = make_fragmented_mca(tmp_path / "r.0.0.mca")
    orig_size = mca_path.stat().st_size

    orig, new, count = worlds.compact_region_file(mca_path, dry_run=True)
    assert orig == orig_size
    assert new == 4 * 4096
    assert count == 2
    assert mca_path.stat().st_size == orig_size  # Unchanged on disk


def test_compact_region_file_already_compact_noop(tmp_path):
    mca_path = make_fragmented_mca(tmp_path / "r.0.0.mca")
    worlds.compact_region_file(mca_path, dry_run=False)
    compact_size = mca_path.stat().st_size

    orig, new, count = worlds.compact_region_file(mca_path, dry_run=False)
    assert orig == compact_size
    assert new == compact_size
    assert count == 2


def test_compact_world_requires_stopped_server(make_server, monkeypatch):
    s = make_server("srv_up")
    make_world(s.dir / "world")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(Fail) as e:
        worlds.compact_world(s)
    assert "Stop 'srv_up'" in str(e.value)


def test_compact_world_success_and_backups(make_server):
    s = make_server("srv_compact")
    make_world(s.dir / "world")
    mca1 = make_fragmented_mca(s.dir / "world" / "region" / "r.0.0.mca")
    mca2 = make_fragmented_mca(s.dir / "world" / "poi" / "r.0.0.mca")

    res = worlds.compact_world(s, dry_run=False, backup=True)
    assert res["files_scanned"] == 2
    assert res["files_compacted"] == 2
    assert res["chunks"] == 4
    assert res["saved_bytes"] == 2 * (3 * 4096)
    assert mca1.stat().st_size == 4 * 4096
    assert mca2.stat().st_size == 4 * 4096

    # Verify pre-compact backup was created
    bk = backups.list_backups(s)
    assert len(bk) >= 1
    assert any("pre-compact" in b.name for b in bk)


def test_cli_world_compact_and_optimize(make_server):
    s = make_server("srv_cli")
    make_world(s.dir / "world")
    make_fragmented_mca(s.dir / "world" / "region" / "r.0.0.mca")

    # Dry-run via CLI
    r1 = CliRunner().invoke(app, ["-s", "srv_cli", "world", "compact", "--dry-run"])
    assert r1.exit_code == 0
    assert "Dry run:" in r1.output
    assert "saved" in r1.output

    # Actual compact via optimize command
    r2 = CliRunner().invoke(app, ["-s", "srv_cli", "world", "optimize", "--no-backup"])
    assert r2.exit_code == 0
    assert "saved" in r2.output

    # Already compact
    r3 = CliRunner().invoke(app, ["-s", "srv_cli", "compact"])
    assert r3.exit_code == 0
    assert "already fully compacted" in r3.output


def one_chunk_region(path, chunk, dead=2):
    """A region file holding `chunk` (length + type + body) at sector 2, followed by `dead` unused sectors."""
    locs = bytearray(4096)
    locs[0:4] = bytes([0, 0, 2, 1])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(locs) + bytes(4096) + chunk.ljust(4096, b"\x00") + bytes(dead * 4096))
    return path


@pytest.mark.parametrize("chunk", [
    struct.pack(">IB", 9, 4) + b"lz4chunk",            # region-file-compression=lz4
    struct.pack(">IB", 9, 127) + b"customco",          # a custom algorithm
    struct.pack(">IB", 1, 0x82),                       # an oversized chunk: its data is in c.x.z.mcc
], ids=["lz4", "custom", "external-mcc"])
def test_compaction_keeps_chunks_it_cannot_read(tmp_path, chunk):
    mca = one_chunk_region(tmp_path / "r.0.0.mca", chunk)
    orig, new, count = worlds.compact_region_file(mca)
    assert (new, count) == (3 * 4096, 1) and mca.stat().st_size == 3 * 4096
    data = mca.read_bytes()
    assert data[0:4] == bytes([0, 0, 2, 1]) and data[8192:8192 + len(chunk)] == chunk


@pytest.mark.parametrize("entry", [
    bytes([0, 0, 1, 1]),            # points into the header
    bytes([0, 0, 2, 0]),            # no sectors
    bytes([0, 0, 90, 1]),           # past the end of the file
], ids=["header", "empty", "outside"])
def test_compaction_leaves_a_damaged_region_file_alone(tmp_path, entry):
    mca = make_fragmented_mca(tmp_path / "r.0.0.mca")
    data = bytearray(mca.read_bytes())
    data[8:12] = entry                       # a third chunk whose header entry doesn't add up
    mca.write_bytes(data)
    orig, new, _ = worlds.compact_region_file(mca)
    assert orig == new and mca.read_bytes() == bytes(data)


def test_compaction_checks_again_inside_the_lock_that_the_server_is_stopped(make_server, monkeypatch):
    s = make_server("srv_race")
    make_world(s.dir / "world")
    mca = make_fragmented_mca(s.dir / "world" / "region" / "r.0.0.mca")
    answers = iter([False, True])                               # stopped when asked first, started by someone before the lock
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: next(answers, True))
    with pytest.raises(Fail, match="Stop 'srv_race'"):
        worlds.compact_world(s)
    assert mca.stat().st_size == 7 * 4096


def test_compaction_does_nothing_when_its_backup_does_not_verify(make_server, monkeypatch):
    from mcctl import backups
    s = make_server("srv_badbackup")
    make_world(s.dir / "world")
    mca = make_fragmented_mca(s.dir / "world" / "region" / "r.0.0.mca")
    monkeypatch.setattr(backups, "status", lambda p: "corrupt")
    with pytest.raises(Fail, match="nothing was changed"):
        worlds.compact_world(s)
    assert mca.stat().st_size == 7 * 4096


class FakeJava:
    """Stands in for subprocess.Popen: records what was typed and how the process was asked to end."""
    def __init__(self, hang=None):
        self.hang, self.typed, self.ended, self.returncode = hang, [], [], 0

    def __call__(self, argv, **kwargs):
        self.argv = argv
        return self

    def communicate(self, input=None, timeout=None):
        self.typed.append(input)
        if self.hang is not None:
            error, self.hang = self.hang, None
            raise error
        return "", ""

    def terminate(self):
        self.ended.append("terminate")

    def kill(self):
        self.ended.append("kill")


def test_a_force_upgrade_types_stop_so_the_server_does_not_run_on(make_server, monkeypatch):
    import subprocess

    from mcctl import provision
    s = make_server("srv_upgrade")
    java = FakeJava()
    monkeypatch.setattr(provision, "ensure_java", lambda major: "java")
    monkeypatch.setattr(subprocess, "Popen", java)
    worlds.run_force_upgrade(s)
    assert java.typed == ["stop\n"] and "--forceUpgrade" in java.argv and not java.ended


@pytest.mark.parametrize("trouble, raised", [("timeout", Fail), ("ctrl-c", KeyboardInterrupt)])
def test_an_interrupted_force_upgrade_asks_the_server_to_stop_before_killing_it(make_server, monkeypatch, trouble, raised):
    import subprocess

    from mcctl import provision
    s = make_server("srv_slow")
    java = FakeJava(hang=subprocess.TimeoutExpired("java", 1) if trouble == "timeout" else KeyboardInterrupt())
    monkeypatch.setattr(provision, "ensure_java", lambda major: "java")
    monkeypatch.setattr(subprocess, "Popen", java)
    with pytest.raises(raised):
        worlds.run_force_upgrade(s)
    assert java.ended == ["terminate"]


@pytest.mark.parametrize("backup", [True, False], ids=["backup", "no-backup"])
def test_a_timed_out_force_upgrade_only_claims_a_backup_it_took(make_server, monkeypatch, backup):
    import subprocess

    from mcctl import provision
    s = make_server("srv_claim")
    make_world(s.dir / "world")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: False)     # the fake Popen below would break tmux calls
    monkeypatch.setattr(provision, "ensure_java", lambda major: "java")
    monkeypatch.setattr(subprocess, "Popen", FakeJava(hang=subprocess.TimeoutExpired("java", 1)))
    with pytest.raises(Fail) as e:
        worlds.compact_world(s, upgrade=True, backup=backup)
    assert ("pre-compact" in str(e.value)) is backup
    assert ("No backup was taken" in str(e.value)) is not backup


def test_compaction_names_the_damaged_file_it_skipped(make_server, monkeypatch):
    said = []
    monkeypatch.setattr(worlds, "warn", said.append)
    s = make_server("srv_damaged")
    make_world(s.dir / "world")
    bad = make_fragmented_mca(s.dir / "world" / "DIM-1" / "region" / "r.0.0.mca")
    data = bytearray(bad.read_bytes())
    data[8:12] = bytes([0, 0, 90, 1])                                             # a chunk past the end of the file
    bad.write_bytes(data)
    short = s.dir / "world" / "region" / "r.0.0.mca"                              # make_world's: 100 bytes, no header
    make_fragmented_mca(s.dir / "world" / "region" / "r.1.0.mca")                 # healthy
    (s.dir / "world" / "region" / "r.2.0.mca").write_bytes(b"")                   # the game makes empty ones: nothing to say
    worlds.compact_world(s, backup=False)
    assert len(said) == 2 and bad.read_bytes() == bytes(data)
    assert str(bad.relative_to(s.dir)) in said[0] and str(short.relative_to(s.dir)) in said[1]


def test_compaction_never_cuts_a_file_whose_header_is_blank(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(worlds, "warn", said.append)
    mca = tmp_path / "r.0.0.mca"
    data = bytes(8192) + b"chunk data".ljust(8192, b"\x00")
    mca.write_bytes(data)
    orig, new, count = worlds.compact_region_file(mca)
    assert (orig, new, count) == (len(data), len(data), 0) and mca.read_bytes() == data
    assert len(said) == 1 and "r.0.0.mca" in said[0]
    # the game keeps a timestamp for a chunk it removed: such a file is healthy, and still shrinks
    mca.write_bytes(bytes(4096) + bytes([0, 0, 0, 9]).ljust(4096, b"\x00") + bytes(8192))
    assert worlds.compact_region_file(mca)[1] == 8192 and len(said) == 1


def test_a_region_file_that_lists_no_chunks_is_left_alone_but_emptied_entities_shrink(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(worlds, "warn", said.append)
    data = bytes(4096) + b"\x65\x00\x00\x00" * 1024 + b"chunk data".ljust(8192, b"\x00")
    for folder, size, warnings in (("region", len(data), 1), ("entities", 8192, 1), ("poi", 8192, 1)):
        (tmp_path / folder).mkdir()
        mca = tmp_path / folder / "r.0.0.mca"
        mca.write_bytes(data)
        worlds.compact_region_file(mca)
        assert mca.stat().st_size == size and len(said) == warnings, folder


def test_a_failed_write_is_said_and_the_file_kept(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(worlds, "warn", said.append)
    mca = make_fragmented_mca(tmp_path / "r.0.0.mca")
    before = mca.read_bytes()

    def full(*a, **kw):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(worlds, "write_atomic", full)
    orig, new, _ = worlds.compact_region_file(mca)
    assert orig == new and mca.read_bytes() == before
    assert len(said) == 1 and "No space left" in said[0]
