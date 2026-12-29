"""`mc api` server.restart / server.countdown / server.cancel / world.new, and the same new-world choices in the terminal."""
import gzip
import json
import socket
import sys
import time
import zipfile
from datetime import datetime

import pytest
from typer.testing import CliRunner

from mcctl import api, backups, core, countdown, events, servers, worlds
from mcctl.cli import app
from test_api import err, ok, run_cli, under_mcserve
from test_worlds import Long, level_bytes, put

OLD_SEED, GIVEN_SEED = -1234512345123, "made up seed 4417"               # typed by hand for these tests


@pytest.fixture
def running(monkeypatch):
    """Every world looks like it is running; set running[0] = False to stop it. No countdown process is ever started."""
    up = [True]
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: up[0])
    monkeypatch.setattr(core.Server, "accepting", lambda self: False)
    return up


@pytest.fixture
def spawned(monkeypatch):
    got = []
    monkeypatch.setattr(countdown.subprocess, "Popen", lambda argv, **kw: got.append(argv))
    return got


# ---------- restart, countdown, cancel ----------
def test_a_restart_with_a_delay_is_the_countdown_mc_already_has(make_server, running, spawned):
    s = make_server("alpha")
    assert ok("server.countdown", world="alpha") == {"world": "alpha", "pending": None}
    before = time.time()
    done = ok("server.restart", world="alpha", seconds=60)
    assert (done["world"], done["scheduled"], done["action"]) == ("alpha", True, "restart")
    assert isinstance(done["at"], int) and before + 59 <= done["at"] <= time.time() + 60
    plan = countdown.pending(s)
    assert spawned == [[sys.executable, "-m", "mcctl", "_countdown", "alpha", plan["id"]]]
    assert ok("server.countdown", world="alpha")["pending"] == {"action": "restart", "at": done["at"]}
    assert err("server.restart", world="alpha", seconds=300) == "busy"
    assert err("server.restart", world="alpha") == "busy"
    assert countdown.pending(s)["id"] == plan["id"] and len(spawned) == 1


@pytest.mark.parametrize("seconds", [5, 3600])
def test_the_delay_limits_are_accepted(make_server, running, spawned, seconds):
    make_server("alpha")
    assert ok("server.restart", world="alpha", seconds=seconds)["scheduled"] is True


@pytest.mark.parametrize("seconds", [4, 3601, 0, -60, 60.0, "60", True, [60]])
def test_a_bad_delay_schedules_nothing(make_server, running, spawned, seconds):
    s = make_server("alpha")
    assert err("server.restart", world="alpha", seconds=seconds) == "bad_request"
    assert not spawned and countdown.pending(s) is None


@pytest.mark.parametrize("args", [{}, {"seconds": 60}])
def test_only_a_running_world_is_restarted(make_server, running, spawned, monkeypatch, args):
    make_server("alpha")
    running[0] = False
    monkeypatch.setattr(servers, "restart", lambda s: pytest.fail("restarted a stopped world"))
    assert err("server.restart", world="alpha", **args) == "not_running" and not spawned


def test_a_silent_docker_is_not_called_not_running(make_server, spawned, monkeypatch):
    make_server("alpha", runtime="docker")
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: False)
    monkeypatch.setattr("mcctl.container.unanswered", lambda name: True)
    assert err("server.restart", world="alpha") == "failed"


@pytest.mark.skipif(sys.platform == "win32", reason="follows the tmux way of launching")
def test_restart_at_once_stops_and_starts_like_mc_restart_and_accepts_no_eula(make_server, running, monkeypatch):
    s = make_server("alpha")
    (s.dir / "eula.txt").write_text("eula=false\n")
    typed, launched = [], []

    def run(self, command, wait=1.5, timeout=None):
        typed.append(command)
        running[0] = False
        return ""

    def tmux(*args, **kw):
        launched.append(args[0])
        running[0] = True
    monkeypatch.setattr(core.Server, "run", run)
    monkeypatch.setattr(core.Server, "listening", lambda self, timeout=0.5: True)
    monkeypatch.setattr(servers, "tmux", tmux)
    monkeypatch.setattr(servers.provision, "ensure_java", lambda major: "/nonexistent/java")
    done = ok("server.restart", world="alpha")
    assert {k: done[k] for k in ("world", "scheduled", "restarted")} == {"world": "alpha", "scheduled": False, "restarted": True}
    assert typed == ["stop"] and launched == ["new-session"]
    assert (s.dir / "eula.txt").read_text() == "eula=false\n"


def test_cancel_says_whether_there_was_anything_to_cancel(make_server, running, spawned):
    s = make_server("alpha")
    assert ok("server.cancel", world="alpha")["cancelled"] is False
    ok("server.restart", world="alpha", seconds=600)
    assert ok("server.cancel", world="alpha")["cancelled"] is True and countdown.pending(s) is None
    assert ok("server.countdown", world="alpha")["pending"] is None
    countdown.schedule(s, "stop", 600)
    assert ok("server.countdown", world="alpha")["pending"]["action"] == "stop"
    assert ok("server.cancel", world="alpha")["cancelled"] is True


def test_cancel_holds_even_when_the_players_cannot_be_told(make_server, running, spawned, monkeypatch):
    s = make_server("alpha")
    countdown.schedule(s, "restart", 600)

    def silent(self, *a, **k):
        raise core.Fail("no answer from the console")
    monkeypatch.setattr(core.Server, "accepting", lambda self: True)
    monkeypatch.setattr(core.Server, "run", silent)
    done = ok("server.cancel", world="alpha")
    assert done["cancelled"] is True and countdown.pending(s) is None and any("players" in n for n in done["notes"])


# ---------- a world with something in it ----------
def gen_settings(seed):
    """data/minecraft/world_gen_settings.dat as Minecraft 26.1+ writes it: {data: {seed, ...}, DataVersion}."""
    root = {"data": {"seed": Long(seed), "dimensions": {"minecraft:overworld": {"type": "minecraft:overworld"}}},
            "DataVersion": 4000}
    return gzip.compress(b"\x0a" + put("") + put(root))


def put_world(folder, layout="26", seed=OLD_SEED):
    """A made world: terrain, players, claims, a folder data pack and a zip data pack."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "region").mkdir()
    (folder / "region" / "r.0.0.mca").write_bytes(b"terrain" * 50)
    (folder / "players" / "data").mkdir(parents=True)
    (folder / "players" / "data" / "someone.dat").write_bytes(b"inventory")
    (folder / "data" / "minecraft").mkdir(parents=True)
    (folder / "data" / "claims.dat").write_bytes(b"claims")
    (folder / "icon.png").write_bytes(b"png")
    level = level_bytes(seed=seed)
    if layout == "26":
        level = gzip.compress(b"\x0a" + put("") + put({"Data": {"LevelName": "w", "DataVersion": 4000}}))
        (folder / "data" / "minecraft" / "world_gen_settings.dat").write_bytes(gen_settings(seed))
    (folder / "level.dat").write_bytes(level)
    pack = folder / "datapacks" / "villages" / "data" / "v"
    pack.mkdir(parents=True)
    (folder / "datapacks" / "villages" / "pack.mcmeta").write_text('{"pack": {}}')
    (pack / "village.json").write_text("{}")
    with zipfile.ZipFile(folder / "datapacks" / "structures.zip", "w") as z:
        z.writestr("pack.mcmeta", '{"pack": {}}')
    return folder


def files(folder):
    """Every file under `folder` with its bytes."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def alpha(make_server):
    s = make_server("alpha", props={"level-type": "somemod:wild", "level-seed": ""})
    put_world(s.world_dir)
    return s


def untouched(s, world_files, props):
    """Nothing changed: the world, the settings, no kept folder and no half-made copy."""
    assert files(s.world_dir) == world_files and (s.dir / "server.properties").read_bytes() == props
    assert not [p for p in s.backups_dir.glob("world-before-*")] and not (s.state_dir / "new-world").exists()


@pytest.fixture
def snapshot(alpha):
    return files(alpha.world_dir), (alpha.dir / "server.properties").read_bytes()


def said_anywhere(answer):
    """Everything that could leave mc: the answer, the event log as other programs get it and as written, and mc.log."""
    log = core.ROOT / "logs" / "mc.log"
    return "\n".join([json.dumps(answer), json.dumps(api.handle("events", {"limit": 200})),
                      events.path().read_text() if events.path().exists() else "", log.read_text() if log.exists() else ""])


# ---------- world.new ----------
def test_a_new_world_keeps_the_old_one_a_checked_zip_and_only_the_data_packs(alpha, snapshot):
    old, _ = snapshot
    done = ok("world.new", world="alpha")
    assert set(done) == {"world", "kept", "backup", "datapacks", "notes"} and done["datapacks"] == 2
    kept = alpha.backups_dir / done["kept"]
    assert done["kept"].startswith("world-before-new-world-") and files(kept) == old
    zipped = alpha.backups_dir / done["backup"]
    assert backups.status(zipped) == "verified" and zipfile.ZipFile(zipped).read("world/region/r.0.0.mca") == b"terrain" * 50
    # before the first start the new world holds the packs, folder and zip, and nothing else of the old world
    assert [p.name for p in alpha.world_dir.iterdir()] == ["datapacks"]
    assert files(alpha.world_dir / "datapacks") == files(kept / "datapacks")
    assert sorted(p.name for p in (alpha.world_dir / "datapacks").iterdir()) == ["structures.zip", "villages"]
    assert alpha.prop("level-type") == "somemod:wild" and alpha.prop("level-seed") == ""     # "same" type, a random seed
    assert not (alpha.state_dir / "new-world").exists()


def test_a_linked_data_pack_arrives_as_a_real_copy(alpha, tmp_path):
    shared = tmp_path / "shared-pack"
    shared.mkdir()
    (shared / "pack.mcmeta").write_text("{}")
    try:
        (alpha.world_dir / "datapacks" / "linked").symlink_to(shared, target_is_directory=True)
    except OSError:
        pytest.skip("links need a right this machine doesn't give")
    (tmp_path / "shared.zip").write_bytes(b"a zip kept elsewhere")
    (alpha.world_dir / "datapacks" / "linked.zip").symlink_to(tmp_path / "shared.zip")
    assert ok("world.new", world="alpha")["datapacks"] == 4
    new = alpha.world_dir / "datapacks"
    assert not (new / "linked").is_symlink() and (new / "linked" / "pack.mcmeta").read_text() == "{}"
    assert not (new / "linked.zip").is_symlink() and (new / "linked.zip").read_bytes() == b"a zip kept elsewhere"


def test_a_new_folder_name_gets_the_data_packs_and_never_lands_on_another_folder(alpha, snapshot):
    (alpha.dir / "other").mkdir()
    with pytest.raises(core.Fail, match="already there"):
        worlds.new_world(alpha, name="other", keep_datapacks=True)
    untouched(alpha, *snapshot)
    assert not list((alpha.dir / "other").iterdir())
    assert worlds.new_world(alpha, name="second", keep_datapacks=True)["datapacks"] == 2
    assert alpha.prop("level-name") == "second" and not (alpha.dir / "world").exists()
    assert sorted(p.name for p in (alpha.dir / "second" / "datapacks").iterdir()) == ["structures.zip", "villages"]


def test_a_broken_pack_list_does_not_turn_a_made_world_into_a_failure(alpha):
    (alpha.dir / "datapacks.lock.json").write_text("[1, 2]")
    assert ok("world.new", world="alpha", keep_datapacks=False)["kept"]


def test_a_chosen_seed_and_type_are_set(alpha):
    done = ok("world.new", world="alpha", seed=f"  {GIVEN_SEED} ", type="flat", backup=False)
    assert done["backup"] is None and not list(alpha.backups_dir.glob("*.zip"))
    assert alpha.prop("level-seed") == GIVEN_SEED and alpha.prop("level-type") == "minecraft:flat"
    assert GIVEN_SEED not in said_anywhere(done)


def test_an_empty_seed_box_means_a_random_seed(alpha):
    alpha.set_prop("level-seed", "left from before")
    ok("world.new", world="alpha", seed="   ", same_seed=False)
    assert alpha.prop("level-seed") == ""


@pytest.mark.parametrize("layout", ["26", "old"])
def test_the_same_seed_is_read_from_where_that_minecraft_keeps_it_and_never_told(make_server, layout):
    s = make_server("alpha")
    put_world(s.world_dir, layout)
    assert worlds.read_seed(s.world_dir) == OLD_SEED
    done = ok("world.new", world="alpha", same_seed=True)
    assert s.prop("level-seed") == str(OLD_SEED)
    assert str(OLD_SEED) not in said_anywhere(done) and "with the same seed" in said_anywhere(done)


@pytest.mark.parametrize("damage", ["gone", "broken", "no_seed"])
def test_a_seed_that_cannot_be_read_changes_nothing(alpha, damage):
    where = alpha.world_dir / "data" / "minecraft" / "world_gen_settings.dat"
    (alpha.world_dir / "level.dat").write_bytes(level_bytes(seed=99) if damage != "gone" else b"junk")
    if damage == "gone":
        where.unlink()
    elif damage == "broken":
        where.write_bytes(b"junk")               # the old seed left in level.dat must not be taken instead
    else:
        where.write_bytes(gzip.compress(b"\x0a" + put("") + put({"data": {"generate_structures": 1}})))
    world, props = files(alpha.world_dir), (alpha.dir / "server.properties").read_bytes()
    assert err("world.new", world="alpha", same_seed=True) == "failed"
    untouched(alpha, world, props)
    assert not list(alpha.backups_dir.glob("*.zip"))


@pytest.mark.parametrize("args", [
    {"seed": "a", "same_seed": True}, {"seed": "x" * 65}, {"seed": "a\nlevel-name=b"}, {"seed": 5}, {"type": "void"},
    {"type": "minecraft:flat"}, {"type": 1}, {"backup": "no"}, {"keep_datapacks": 0}, {"same_seed": "yes"}, {"name": "x"}])
def test_bad_arguments_change_nothing(alpha, snapshot, args):
    assert err("world.new", world="alpha", **args) == "bad_request"
    untouched(alpha, *snapshot)


def test_a_running_world_and_one_mc_serv_runs_are_left_alone(alpha, snapshot, monkeypatch):
    under_mcserve(alpha)
    for verb, args in (("world.new", {}), ("server.cancel", {}), ("server.restart", {}), ("server.restart", {"seconds": 60})):
        assert err(verb, world="alpha", **args) == "owned_by_mcserve", verb
    assert ok("server.countdown", world="alpha")["pending"] is None
    (alpha.dir / core.MCSERVE_MARKER).unlink()
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    assert err("world.new", world="alpha") == "running"
    untouched(alpha, *snapshot)


def test_a_world_that_was_never_made_is_not_made_new(make_server):
    s = make_server("alpha")
    assert err("world.new", world="alpha") == "failed"
    (s.world_dir / "datapacks").mkdir(parents=True)                  # what a new world looks like before its first start
    assert err("world.new", world="alpha") == "failed"
    assert [p.name for p in s.world_dir.iterdir()] == ["datapacks"] and not s.backups_dir.exists()


def test_without_keeping_data_packs_the_new_world_starts_empty_and_the_list_follows(alpha):
    lock = {"schema": 1, "packs": {"abc": {"filename": "structures.zip", "title": "Structures"}}}
    (alpha.dir / "datapacks.lock.json").write_text(json.dumps(lock))
    done = ok("world.new", world="alpha", keep_datapacks=False)
    assert done["datapacks"] == 0 and not alpha.world_dir.exists()
    assert json.loads((alpha.dir / "datapacks.lock.json").read_text())["packs"] == {}
    assert json.loads((alpha.backups_dir / f"{done['kept']}.datapacks.lock.json").read_text()) == lock


def test_a_listed_pack_that_is_carried_over_stays_listed(alpha):
    packs = {"abc": {"filename": "structures.zip"}}
    (alpha.dir / "datapacks.lock.json").write_text(json.dumps({"schema": 1, "packs": packs}))
    ok("world.new", world="alpha")
    assert json.loads((alpha.dir / "datapacks.lock.json").read_text())["packs"] == packs


def test_a_backup_that_fails_its_check_changes_nothing(alpha, snapshot, monkeypatch):
    monkeypatch.setattr(backups, "verify", lambda p, record=True: {"ok": False, "problem": "corrupt entry"})
    assert err("world.new", world="alpha") == "failed"
    untouched(alpha, *snapshot)


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), core.Fail("not enough disk")])
def test_a_backup_that_cannot_be_made_changes_nothing(alpha, snapshot, monkeypatch, error):
    def fail(*a, **k):
        raise error
    monkeypatch.setattr(backups.zipfile.ZipFile, "write", fail)
    assert err("world.new", world="alpha") == "failed"
    untouched(alpha, *snapshot)
    assert not list(alpha.backups_dir.glob("*.zip*"))


def test_data_packs_that_cannot_be_copied_change_nothing(alpha, snapshot, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk says no")
    monkeypatch.setattr(worlds.platform, "clone_tree", fail)
    assert err("world.new", world="alpha", backup=False) == "failed"
    untouched(alpha, *snapshot)


@pytest.mark.parametrize("break_at", ["level-seed", "level-type"])
def test_a_failure_after_the_move_puts_the_old_world_back(alpha, snapshot, monkeypatch, break_at):
    real = core.Server.set_prop

    def set_prop(self, key, value):
        if key == break_at:
            raise OSError("disk says no")
        real(self, key, value)
    monkeypatch.setattr(core.Server, "set_prop", set_prop)
    answer = api.handle("world.new", {"world": "alpha", "type": "flat", "seed": GIVEN_SEED})
    assert answer["error"] == "failed" and "put back" in answer["message"] and GIVEN_SEED not in said_anywhere(answer)
    untouched(alpha, *snapshot)


def test_being_told_to_stop_half_way_puts_the_old_world_back(alpha, snapshot, monkeypatch):
    def stop(self, key, value):
        raise SystemExit(1)
    monkeypatch.setattr(core.Server, "set_prop", stop)
    assert err("world.new", world="alpha") == "interrupted"
    untouched(alpha, *snapshot)


def test_bukkit_style_nether_and_end_go_with_the_world_and_come_back_on_failure(make_server, monkeypatch):
    s = make_server("alpha", loader="paper")
    put_world(s.world_dir, "old")
    for name, dim in (("world_nether", "DIM-1"), ("world_the_end", "DIM1")):
        (s.dir / name / dim).mkdir(parents=True)
        (s.dir / name / "level.dat").write_bytes(level_bytes())
    before = {n: files(s.dir / n) for n in ("world", "world_nether", "world_the_end")}
    real = backups.shutil.move

    def move(src, dst):
        if str(src).endswith("world_the_end") and "backups" in str(dst):
            raise OSError("disk says no")
        return real(src, dst)
    monkeypatch.setattr(backups.shutil, "move", move)
    assert err("world.new", world="alpha", backup=False) == "failed"
    assert {n: files(s.dir / n) for n in before} == before and not list(s.backups_dir.glob("world-before-*"))
    monkeypatch.setattr(backups.shutil, "move", real)
    done = ok("world.new", world="alpha", same_seed=True)
    kept = s.backups_dir / done["kept"]
    assert files(kept / "world_nether") == before["world_nether"] and files(kept / "world_the_end") == before["world_the_end"]
    assert not (s.dir / "world_nether").exists() and not (s.dir / "world_the_end").exists()
    assert [p.name for p in s.world_dir.iterdir()] == ["datapacks"]


def test_two_worlds_put_aside_in_one_second_do_not_nest(make_server, monkeypatch):
    s = make_server("alpha")

    class Stopped(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, 3, 4, 5)
    monkeypatch.setattr(backups, "datetime", Stopped)
    names = []
    for _ in range(2):
        put_world(s.world_dir)
        names.append(backups.move_world_aside(s, "new-world")[0][1].name)
    assert names[1] == names[0] + "-2" and not (s.backups_dir / names[0] / "world").exists()


def test_the_command_takes_the_seed_on_stdin_and_answers_in_one_line(make_server):
    with socket.socket() as probe:                        # a port nothing on this machine uses: the command checks it
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    s = make_server("alpha", port=port)
    put_world(s.world_dir)
    r = run_cli("world.new", stdin=json.dumps({"world": "alpha", "seed": GIVEN_SEED}))
    assert r.returncode == 0 and r.stderr == "" and r.stdout.count("\n") == 1, r.stdout
    assert json.loads(r.stdout)["data"]["datapacks"] == 2 and GIVEN_SEED not in said_anywhere(r.stdout)
    assert s.prop("level-seed") == GIVEN_SEED


def test_seeds_written_into_events_before_are_not_passed_on(make_server):
    make_server("alpha")
    events.add("alpha", "info", "new normal world prepared with seed 123 456")
    assert ok("events", world="alpha")["events"][-1]["text"] == "new normal world prepared"


# ---------- mc world new ----------
def terminal(*args):
    return CliRunner().invoke(app, ["-s", "alpha", "world", "new", *args])


def test_mc_world_new_backs_up_and_keeps_the_data_packs_by_default(alpha):
    r = terminal()
    assert r.exit_code == 0, r.output
    assert [backups.status(p) for p in alpha.backups_dir.glob("before-new-world-*.zip")] == ["verified"]
    assert sorted(p.name for p in (alpha.world_dir / "datapacks").iterdir()) == ["structures.zip", "villages"]
    assert alpha.prop("level-type") == "minecraft:normal"          # the terminal's default type, as before


def test_mc_world_new_choices(alpha):
    r = terminal("--same-seed", "--type", "same", "--no-backup", "--no-datapacks")
    assert r.exit_code == 0, r.output
    assert alpha.prop("level-seed") == str(OLD_SEED) and alpha.prop("level-type") == "somemod:wild"
    assert not alpha.world_dir.exists() and not list(alpha.backups_dir.glob("*.zip"))
    assert str(OLD_SEED) not in r.output and str(OLD_SEED) not in said_anywhere(r.output)


def test_mc_world_new_refuses_two_seeds(alpha, snapshot):
    r = terminal("--same-seed", "--seed", "5")
    assert r.exit_code != 0
    untouched(alpha, *snapshot)


def test_mc_world_new_still_works_before_the_first_start(make_server):
    s = make_server("alpha")
    r = terminal("--seed", "42")
    assert r.exit_code == 0 and s.prop("level-seed") == "42", r.output
    assert not list(s.backups_dir.glob("*.zip"))
