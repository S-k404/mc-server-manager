"""Switching mods off and on, the saved copies of the mods folder and rollback, presets. Offline: Modrinth is made unreachable."""
import json
import zipfile

import pytest
from typer.testing import CliRunner

from mcctl import core, mods
from mcctl.cli import app
from mcctl.core import Fail


@pytest.fixture
def box(make_server, monkeypatch):
    s = make_server("a")
    s.mods_dir.mkdir()

    def unreachable(*a, **k):
        raise Fail("Modrinth cannot be reached (a test)")

    monkeypatch.setattr(mods, "http", unreachable)
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: False)
    return s


def jar(s, name, mod_id=None, version="1.0", needs=None):
    """A real fabric mod jar (a zip with fabric.mod.json) in the mods folder."""
    meta = {"schemaVersion": 1, "id": mod_id or name.removesuffix(".jar"), "version": version, "name": name,
            "depends": {n: "*" for n in (needs or [])}}
    with zipfile.ZipFile(s.mods_dir / name, "w") as z:
        z.writestr("fabric.mod.json", json.dumps(meta))
    return s.mods_dir / name


def names(s):
    return sorted(p.name for p in s.mods_dir.iterdir())


def tracked(s, filename, slug):
    """Put a jar under the lockfile as if it had come from Modrinth."""
    e = mods.ModEntry(project_id="P" + slug, slug=slug, title=slug.title(), version_id="v1", version_number="1.0", filename=filename,
                      sha1=core.sha1(s.mods_dir / filename))
    mods.write_lock(s, {e.project_id: e}, [])
    return e


# ---------- switching off and on ----------
def test_a_manual_mod_is_switched_off_and_on(box):
    jar(box, "alpha.jar")
    mods.disable(box, "alpha")
    assert names(box) == ["alpha.jar.disabled"]
    assert mods.sync(box) == ({}, []) and mods.disabled_files(box) == ["alpha.jar.disabled"]     # sync does not bring it back
    mods.enable(box, "alpha")
    assert names(box) == ["alpha.jar"] and mods.sync(box)[1] == ["alpha.jar"] and mods.disabled_files(box) == []


def test_a_tracked_mod_keeps_its_entry_while_off_and_needs_no_lookup_to_come_back(box):
    jar(box, "lith.jar")
    e = tracked(box, "lith.jar", "lithium")
    mods.disable(box, "lithium")
    assert mods.read_lock(box)[0] == {} and mods.read_disabled(box)["lith.jar"]["slug"] == "lithium"
    mods.enable(box, "Lithium")                                                                 # by title, any capitals
    entries, manual = mods.read_lock(box)
    assert manual == [] and entries[e.project_id].slug == "lithium" and entries[e.project_id].sha1 == e.sha1
    assert "disabled" in json.loads((box.dir / mods.LOCK).read_text()) and mods.read_disabled(box) == {}


def test_enable_finds_a_mod_by_file_name_too(box):
    jar(box, "alpha.jar")
    mods.disable(box, "alpha.jar")
    mods.enable(box, "alpha.jar.disabled")
    assert names(box) == ["alpha.jar"]


def test_disable_and_enable_say_what_is_wrong(box, monkeypatch):
    jar(box, "alpha.jar")
    with pytest.raises(Fail, match="not installed"):
        mods.disable(box, "nothing")
    with pytest.raises(Fail, match="not switched off"):
        mods.enable(box, "alpha")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(Fail, match="Stop"):
        mods.disable(box, "alpha")
    assert names(box) == ["alpha.jar"]


def test_enable_will_not_overwrite_a_jar_with_the_same_name(box):
    jar(box, "alpha.jar")
    mods.disable(box, "alpha")
    jar(box, "alpha.jar", version="2.0")                                                        # somebody added another copy meanwhile
    with pytest.raises(Fail, match="already exists"):
        mods.enable(box, "alpha")
    assert names(box) == ["alpha.jar", "alpha.jar.disabled"]


def test_switching_off_a_library_warns_about_the_mod_that_needs_it(box, capsys):
    jar(box, "lib.jar", "libmod")
    jar(box, "user.jar", "usermod", needs=["libmod"])
    mods.disable(box, "lib")
    out = capsys.readouterr().out
    assert "lack something" in out and "libmod" in out


def test_a_switched_off_jar_is_invisible_to_the_doctor(box):
    from mcctl import moddoctor
    jar(box, "lib.jar", "libmod")
    mods.disable(box, "lib")
    assert not [f for f in moddoctor.check(box) if "libmod" in f.message]


def test_the_commands(box):
    jar(box, "alpha.jar")
    runner = CliRunner()
    assert runner.invoke(app, ["-s", "a", "mods", "disable", "alpha"]).exit_code == 0
    out = runner.invoke(app, ["-s", "a", "mods"]).output
    assert "switched off" in out and "mods enable alpha" in out
    assert runner.invoke(app, ["-s", "a", "mods", "enable", "alpha"]).exit_code == 0 and names(box) == ["alpha.jar"]


# ---------- copies and rollback ----------
def test_a_copy_is_made_once_and_not_again_for_the_same_mods(box):
    jar(box, "alpha.jar")
    first = mods.snapshot(box, "before adding beta")
    assert first and (first / "files" / "alpha.jar").is_file() and json.loads((first / "info.json").read_text())["why"] == "before adding beta"
    assert mods.snapshot(box, "again") is None and len(mods.snapshots(box)) == 1


def test_no_mods_means_no_copy(box):
    assert mods.snapshot(box, "nothing there") is None and mods.snapshots(box) == []


def test_only_the_newest_five_copies_stay(box, monkeypatch):
    stamps = iter(f"20261001-1200{n:02d}" for n in range(30))
    monkeypatch.setattr(mods.time, "strftime", lambda fmt: next(stamps))
    for i in range(8):
        jar(box, f"m{i}.jar")
        mods.snapshot(box, f"change {i}")
    rows = mods.snapshot_rows(box)
    assert len(rows) == 5 and rows[0][2] == "change 7" and rows[-1][2] == "change 3"       # numbered newest first


def test_a_copy_that_cannot_be_made_never_stops_the_change(box, monkeypatch, capsys):
    jar(box, "alpha.jar")
    monkeypatch.setattr(mods, "require_disk", lambda *a, **k: (_ for _ in ()).throw(Fail("Not enough free disk space")))
    assert mods.snapshot(box, "x") is None
    assert "Going on without one" in " ".join(capsys.readouterr().out.split())            # (the terminal may wrap the line)


def test_rollback_restores_the_mods_and_the_lockfile_and_can_be_undone(box):
    jar(box, "alpha.jar")
    e = tracked(box, "alpha.jar", "alpha")
    mods.snapshot(box, "state one")
    jar(box, "beta.jar")                                                                        # the change
    (box.mods_dir / "alpha.jar").unlink()
    mods.write_lock(box, {}, ["beta.jar"])
    mods.rollback(box)
    assert names(box) == ["alpha.jar"] and mods.read_lock(box)[0][e.project_id].slug == "alpha"
    mods.rollback(box)                                                                          # undo: back to beta only
    assert names(box) == ["beta.jar"] and mods.read_lock(box)[1] == ["beta.jar"]


def test_rollback_to_an_older_numbered_copy(box, monkeypatch):
    stamps = iter(f"20261001-1200{n:02d}" for n in range(30))
    monkeypatch.setattr(mods.time, "strftime", lambda fmt: next(stamps))
    jar(box, "one.jar"); mods.snapshot(box, "s1")                                               # noqa: E702
    jar(box, "two.jar"); mods.snapshot(box, "s2")                                               # noqa: E702
    jar(box, "three.jar")
    assert [r[2] for r in mods.snapshot_rows(box)] == ["s2", "s1"]
    mods.rollback(box, "2")                                                                     # the oldest: only one.jar
    assert names(box) == ["one.jar"]


def test_rolling_back_to_the_oldest_copy_survives_the_pruning(box, monkeypatch):
    stamps = iter(f"20261001-1200{n:02d}" for n in range(60))
    monkeypatch.setattr(mods.time, "strftime", lambda fmt: next(stamps))
    for i in range(5):
        jar(box, f"m{i}.jar")
        mods.snapshot(box, f"s{i}")
    jar(box, "extra.jar")
    mods.rollback(box, "5")                                                                     # the oldest, which the new copy would push out
    assert names(box) == ["m0.jar"]


def test_rollback_says_when_nothing_would_change(box, capsys):
    jar(box, "alpha.jar")
    mods.snapshot(box, "x")
    mods.rollback(box)
    assert "already are exactly" in capsys.readouterr().out and len(mods.snapshots(box)) == 1


def test_rollback_needs_a_copy_a_valid_number_and_a_stopped_server(box, monkeypatch):
    with pytest.raises(Fail, match="no saved copy"):
        mods.rollback(box)
    jar(box, "alpha.jar")
    mods.snapshot(box, "x")
    jar(box, "beta.jar")
    with pytest.raises(Fail, match="No copy number"):
        mods.rollback(box, "9")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    with pytest.raises(Fail, match="Stop"):
        mods.rollback(box)
    assert names(box) == ["alpha.jar", "beta.jar"]


def test_changes_make_a_copy_first(box, monkeypatch):
    jar(box, "alpha.jar")
    calls = []
    monkeypatch.setattr(mods, "snapshot", lambda s, why: calls.append(why))
    mods.remove(box, ["alpha"])
    assert calls == ["before removing alpha"] and names(box) == []
    jar(box, "beta.jar")
    mods.disable(box, "beta")
    assert calls[-1] == "before switching off beta.jar"
    mods.enable(box, "beta")
    assert calls[-1] == "before switching on beta.jar"


def test_snapshot_commands(box):
    jar(box, "alpha.jar")
    runner = CliRunner()
    assert "No saved copy" in runner.invoke(app, ["-s", "a", "mods", "snapshots"]).output
    mods.snapshot(box, "because")
    jar(box, "beta.jar")
    assert "because" in runner.invoke(app, ["-s", "a", "mods", "snapshots"]).output
    assert runner.invoke(app, ["-s", "a", "mods", "rollback", "1"]).exit_code == 0 and names(box) == ["alpha.jar"]


# ---------- presets ----------
def test_a_preset_installs_its_mods(box, monkeypatch):
    seen = []
    monkeypatch.setattr(mods, "add", lambda s, names, _seen=None, notes=False: seen.append(list(names)))
    mods.add_preset(box, "Performance")
    assert seen == [list(mods.PRESETS["performance"])]
    with pytest.raises(Fail, match="Presets:"):
        mods.add_preset(box, "party")


def test_the_preset_option_and_plain_names_work_together(box, monkeypatch):
    seen = []
    monkeypatch.setattr(mods, "add", lambda s, names, _seen=None, notes=False: seen.append(list(names)))
    r = CliRunner().invoke(app, ["-s", "a", "mods", "add", "--preset", "voice", "extra-mod"])
    assert r.exit_code == 0 and seen == [["simple-voice-chat"], ["extra-mod"]]


def test_mods_add_with_neither_a_name_nor_a_preset_says_which_mod(box):
    r = CliRunner().invoke(app, ["-s", "a", "mods", "add"])
    assert r.exit_code != 0 and "Which mod?" in str(r.exception)


def test_presets_are_real_looking_slugs():
    for slugs in mods.PRESETS.values():
        assert slugs and all(s == s.lower() and " " not in s for s in slugs)
