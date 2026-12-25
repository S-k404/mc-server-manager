"""`mc tune`: which speed mods a server has, and the guarded install of the missing ones. Modrinth and the backup are faked."""
import zipfile

import pytest
from typer.testing import CliRunner

from mcctl import backups, events, mods, platform, tune
from mcctl.cli import app
from mcctl.core import Fail
from test_moddoctor import fabric_jar, put


def states(report):
    return {i.booster.title: i.state for i in report.items}


@pytest.fixture
def shop(make_server, monkeypatch):
    """A Fabric server with a world, a fake Modrinth (`shop.versions`: slug -> version dict or None) and a fake mods.add/backup that record what happened."""
    s = make_server("main", props={"view-distance": "8"})
    s.world_dir.mkdir()
    (s.world_dir / "level.dat").write_bytes(b"x")
    log = type("Log", (), {})()
    log.versions, log.added, log.backups = {}, [], []
    ids = {"krypton": "krypton", "c2me-fabric": "c2me", "noisium": "noisium", "scalablelux": "scalablelux",
           "lithium": "lithium", "ferrite-core": "ferritecore", "modernfix": "modernfix", "vmp-fabric": "vmp"}

    def latest(slug, mc_version, loader):
        assert mc_version == "26.3" and "fabric" in loader
        return log.versions.get(slug)

    def add(srv, names, _seen=None, notes=False):
        log.added.append(list(names))
        for n in names:
            put(srv, f"{n}.jar", fabric_jar(ids[n]))

    monkeypatch.setattr(mods, "latest_version", latest)
    monkeypatch.setattr(mods, "add", add)
    def backup(srv, label="world"):
        log.backups.append(label)
        path = srv.dir / f"{label}.zip"
        with zipfile.ZipFile(path, "w") as z:
            if log.backup_ok:
                z.writestr("world/level.dat", b"x")
        backups.verify(path)                                       # records the result next to it, as the real one does
        return path

    log.backup_ok = True
    monkeypatch.setattr(backups, "make_backup", backup)
    log.s = s
    return log


def release(number="1.0.0"):
    return {"version_type": "release", "version_number": number}


CHUNK = ["Krypton", "C2ME", "Noisium", "ScalableLux"]
MORE = ["Lithium", "FerriteCore", "ModernFix", "Very Many Players"]
SLUGS = ["krypton", "c2me-fabric", "noisium", "scalablelux", "lithium", "ferrite-core", "modernfix", "vmp-fabric"]


def all_released(**special):
    """Every booster has a release on the fake Modrinth, except where `special` (slug with '-' as '_') says otherwise."""
    out = {slug: release() for slug in SLUGS}
    out.update({k.replace("_", "-"): v for k, v in special.items()})
    return out


# ---------- the check ----------
def test_check_finds_a_mod_by_the_id_in_its_jar_whatever_the_file_is_called(make_server):
    s = make_server()
    put(s, "some-odd-name-1.2.jar", fabric_jar("krypton"))
    put(s, "C2ME-fabric-mc26.3-0.3.0.jar", fabric_jar("c2me"))
    r = tune.check(s)
    assert r.supported and states(r) == {"Krypton": "installed", "C2ME": "installed", "Noisium": "missing", "ScalableLux": "missing",
                                         "Lithium": "missing", "FerriteCore": "missing", "ModernFix": "missing", "Very Many Players": "missing"}
    assert [i.booster.title for i in r.missing] == ["Noisium", "ScalableLux", *MORE]


def test_the_tick_memory_and_player_mods_are_found_by_the_id_in_their_jar(make_server):
    s = make_server()
    put(s, "lithium-fabric-0.15.jar", fabric_jar("lithium"))
    put(s, "ferritecore-9.0-fabric.jar", fabric_jar("ferritecore"))
    put(s, "vmp-fabric-mc26.3-0.2.jar", fabric_jar("vmp"))
    r = tune.check(s)
    assert states(r) == {**{t: "missing" for t in CHUNK}, "Lithium": "installed", "FerriteCore": "installed",
                              "ModernFix": "missing", "Very Many Players": "installed"}
    assert [i.booster.title for i in r.missing] == [*CHUNK, "ModernFix"]


def test_every_booster_names_what_it_speeds_up_and_none_is_listed_twice():
    assert [b.slug for b in tune.BOOSTERS] == SLUGS and len({b.title for b in tune.BOOSTERS}) == len(SLUGS)
    assert {b.stage for b in tune.BOOSTERS} == {"send", "generate", "light", "tick", "memory", "players"}
    assert [b.slug for b in tune.BOOSTERS if b.world] == ["c2me-fabric", "noisium", "scalablelux"]        # only chunk-data mods need a backup
    assert all(b.what and b.title.isascii() and b.what.isascii() for b in tune.BOOSTERS)


def test_check_also_trusts_the_slug_mc_installed_it_under(make_server):
    s = make_server()
    put(s, "x.jar", fabric_jar("something-else"))
    mods.write_lock(s, {"p": mods.ModEntry("p", "noisium", "Noisium", "v", "1", "x.jar", "0" * 40)}, [])
    assert states(tune.check(s))["Noisium"] == "installed"


def test_a_second_lighting_engine_is_never_added(make_server):
    s = make_server()
    put(s, "starlight.jar", fabric_jar("starlight"))
    r = tune.check(s)
    assert states(r)["ScalableLux"] == "clash" and "ScalableLux" not in [i.booster.title for i in r.missing]
    assert any("starlight is already the lighting engine" in text for _, text in tune.lines(s, r))


@pytest.mark.parametrize("loader, word", [("vanilla", "Vanilla"), ("paper", "Paper"), ("forge", "Forge")])
def test_other_loaders_get_a_reason_and_no_changes(make_server, shop, loader, word):
    s = make_server("other", loader=loader, port=25570)
    r = tune.check(s)
    assert not r.supported and word in r.reason and r.items == ()
    assert tune.apply(s) == ([], []) and shop.added == [] and shop.backups == []


def test_the_view_distance_cost_is_worked_out(make_server):
    assert [tune.chunks_around(v) for v in (2, 6, 8, 10)] == [25, 169, 289, 441]
    s = make_server(props={"view-distance": "8"})
    text = " ".join(t for _, t in tune.lines(s, tune.check(s)))
    assert "View distance 8: 289 chunks" in text and "set view-distance" in text and "Chunky" in text
    assert f"mc -s {s.name} pregen start" in text and "chunky radius" not in text            # the command, not hand-typed console lines
    s2 = make_server("junk", port=25570, props={"view-distance": "lots"})
    assert tune.view_distance(s2) == 10


def test_the_report_lines_are_plain_text_with_the_ascii_marks(make_server, monkeypatch):
    monkeypatch.setattr(platform, "power_notes", lambda: [])
    s = make_server()
    put(s, "k.jar", fabric_jar("krypton"))
    out = [t for _, t in tune.lines(s, tune.check(s))]
    assert out[0].startswith("[ok] Krypton") and out[1].startswith("[!] C2ME: not installed")
    assert all(t.isascii() for t in out)


# ---------- the Mac and the JVM ----------
POWER = ["Low Power Mode is on: macOS slows the CPU to save power, so chunks and game ticks take longer. Turn it off in System Settings > Battery.",
         "The Mac is on battery power: plug it in to keep a server at full speed."]


def test_the_mac_power_notes_come_first_as_warnings(make_server, monkeypatch):
    monkeypatch.setattr(platform, "power_notes", lambda: list(POWER))
    s = make_server()
    r = tune.check(s)
    assert r.power == tuple(POWER)
    out = tune.lines(s, r)
    assert out[0] == ("yellow", "[!] " + POWER[0]) and out[1] == ("yellow", "[!] " + POWER[1]) and out[2][1].startswith("[!] Krypton")


def test_a_calm_mac_adds_no_lines(make_server, monkeypatch):
    monkeypatch.setattr(platform, "power_notes", lambda: [])
    s = make_server()
    assert tune.check(s).power == () and not [t for _, t in tune.lines(s, tune.check(s)) if "Low Power" in t or "battery" in t]


@pytest.mark.parametrize("loader", ["vanilla", "paper", "forge"])
def test_a_server_the_mods_do_not_cover_still_gets_the_power_notes(make_server, monkeypatch, loader):
    monkeypatch.setattr(platform, "power_notes", lambda: list(POWER[:1]))
    s = make_server("other", loader=loader, port=25570)
    r = tune.check(s)
    assert not r.supported and r.power == (POWER[0],)
    out = [t for _, t in tune.lines(s, r)]
    assert out[0] == r.reason and out[1] == "[!] " + POWER[0]


def test_the_command_shows_the_power_notes_with_their_marks_intact(make_server, monkeypatch):
    monkeypatch.setattr(platform, "power_notes", lambda: list(POWER))
    s = make_server("main")
    out = run(s)
    assert out.exit_code == 0 and "[!] Low Power Mode is on" in out.output and "[!] The Mac is on battery power" in " ".join(out.output.split())


def test_compact_headers_are_reported_on_with_java_25(make_server):
    s = make_server("main", java_major=25)
    assert tune.check(s).java == tune.Java(25, "g1", True) and tune.check(s).java.active
    assert ("green", "[ok] Java 25: compact object headers on (less memory per object)") in tune.lines(s, tune.check(s))


def test_compact_headers_switched_off_say_how_to_turn_them_on(make_server):
    s = make_server("main", java_major=25, compact_headers=False)
    [(style, text)] = [line for line in tune.lines(s, tune.check(s)) if "compact" in line[1]]
    assert style == "yellow" and text.startswith("[!] Java 25: compact object headers are off")
    assert "mc -s main set compact_headers true" in text and "restart" in text


def test_compact_headers_are_explained_where_they_cannot_be_used(make_server):
    old = make_server("old", java_major=21)
    assert [t for _, t in tune.lines(old, tune.check(old)) if "compact" in t] == ["Java 21: compact object headers need Java 25 or newer."]
    z = make_server("z", port=25570, java_major=25, gc="zgc")
    [text] = [t for _, t in tune.lines(z, tune.check(z)) if "compact" in t]
    assert "only used with the g1 collector" in text and "zgc" in text and not text.startswith("[")


def test_the_java_line_matches_what_the_server_is_really_started_with(make_server):
    cases = ({"java_major": 25}, {"java_major": 21}, {"java_major": 25, "gc": "zgc"}, {"java_major": 25, "compact_headers": False})
    for n, kw in enumerate(cases):
        s = make_server(f"j{n}", port=25570 + n, **kw)
        assert tune.check(s).java.active is ("-XX:+UseCompactObjectHeaders" in s.java_flags()), kw


def test_vanilla_and_paper_servers_get_the_java_line_too(make_server):
    s = make_server("plain", loader="vanilla", port=25570, java_major=25)
    assert any("compact object headers on" in t for _, t in tune.lines(s, tune.check(s)))


# ---------- installing ----------
def test_apply_installs_releases_backs_up_first_and_logs_it(shop):
    shop.versions = all_released(c2me_fabric=release("0.3.1"))
    done, left = tune.apply(shop.s)
    assert done == [*CHUNK, *MORE] and left == []
    assert shop.added == [[slug] for slug in SLUGS]
    assert shop.backups == ["before-tune"]
    assert "chunk speed: installed Krypton, C2ME" in events.recent(1)[0]["text"]
    assert tune.check(shop.s).missing == []
    assert tune.apply(shop.s) == ([], []) and len(shop.added) == 8 and shop.backups == ["before-tune"]       # nothing missing: nothing asked, installed or backed up


def test_a_beta_build_is_left_out_unless_asked_for(shop):
    shop.versions = all_released(c2me_fabric={"version_type": "alpha", "version_number": "0.3.0+alpha.1"}, noisium=None)
    done, left = tune.apply(shop.s)
    assert done == ["Krypton", "ScalableLux", *MORE]
    why = dict(left)
    assert "is an alpha one" in why["C2ME"] and "--prerelease" in why["C2ME"] and "0.3.0+alpha.1" in why["C2ME"]
    assert "no 26.3 Fabric build yet" in why["Noisium"]
    assert shop.added == [["krypton"], ["scalablelux"], ["lithium"], ["ferrite-core"], ["modernfix"], ["vmp-fabric"]]
    done2, left2 = tune.apply(shop.s, prerelease=True)
    assert done2 == ["C2ME"] and [t for t, _ in left2] == ["Noisium"]


def test_a_mod_that_does_not_touch_chunk_data_needs_no_backup(shop):
    shop.versions = {"krypton": release()}
    done, _ = tune.apply(shop.s)
    assert done == ["Krypton"] and shop.backups == []


def test_the_tick_memory_and_player_mods_need_no_backup_either(shop):
    shop.versions = {slug: release() for slug in ("lithium", "ferrite-core", "modernfix", "vmp-fabric")}
    done, left = tune.apply(shop.s)
    assert done == MORE and shop.backups == [] and shop.added == [["lithium"], ["ferrite-core"], ["modernfix"], ["vmp-fabric"]]
    assert [t for t, _ in left] == CHUNK                           # no build for those in this shop, said once each


def test_a_beta_of_a_memory_mod_also_needs_prerelease(shop):
    shop.versions = {"ferrite-core": {"version_type": "beta", "version_number": "9.0.0-beta.2"}}
    done, left = tune.apply(shop.s)
    assert done == [] and "is a beta one" in dict(left)["FerriteCore"] and "--prerelease" in dict(left)["FerriteCore"]
    assert tune.apply(shop.s, prerelease=True)[0] == ["FerriteCore"]


def test_no_world_yet_means_nothing_to_back_up(shop):
    import shutil
    shutil.rmtree(shop.s.world_dir)
    shop.versions = {"noisium": release()}
    assert tune.apply(shop.s)[0] == ["Noisium"] and shop.backups == []


def test_nothing_is_installed_when_the_backup_fails(shop, monkeypatch):
    def boom(srv, label="world"):
        raise Fail("disk full")
    monkeypatch.setattr(backups, "make_backup", boom)
    shop.versions = {"c2me-fabric": release()}
    with pytest.raises(Fail):
        tune.apply(shop.s)
    assert shop.added == []


def test_modrinth_being_unreachable_is_reported_not_raised(shop, monkeypatch):
    def down(*a, **k):
        raise Fail("Modrinth did not answer")
    monkeypatch.setattr(mods, "latest_version", down)
    done, left = tune.apply(shop.s)
    assert done == [] and len(left) == 8 and all("couldn't ask Modrinth" in why for _, why in left)
    assert shop.added == [] and shop.backups == []


def test_a_download_that_did_not_land_is_not_reported_as_installed(shop, monkeypatch):
    shop.versions = {"krypton": release(), "noisium": release()}
    monkeypatch.setattr(mods, "add", lambda srv, names, **k: put(srv, "krypton.jar", fabric_jar("krypton")))
    done, left = tune.apply(shop.s)
    assert done == ["Krypton"] and ("Noisium", "the download didn't finish (see above)") in left
    assert [title for title, _ in left] == ["C2ME", "ScalableLux", *MORE, "Noisium"]      # the others have no version in this shop


def test_a_backup_that_does_not_verify_stops_the_install(shop):
    shop.backup_ok = False
    shop.versions = {"c2me-fabric": release(), "krypton": release()}
    with pytest.raises(Fail, match="did not verify, so nothing was installed"):
        tune.apply(shop.s)
    assert shop.added == [] and tune.check(shop.s).missing != []


def test_one_failed_download_leaves_the_others_installed_and_is_named(shop, monkeypatch):
    shop.versions = all_released()
    real_add = mods.add

    def flaky(srv, names, **k):
        if names == ["c2me-fabric"]:
            raise Fail("Download of c2me failed")
        real_add(srv, names, **k)
    monkeypatch.setattr(mods, "add", flaky)
    done, left = tune.apply(shop.s)
    assert done == ["Krypton", "Noisium", "ScalableLux", *MORE]
    assert left == [("C2ME", "the install stopped: Download of c2me failed")]          # said once, not also "didn't finish"
    assert "chunk speed: installed Krypton, Noisium, ScalableLux, Lithium" in events.recent(1)[0]["text"]


# ---------- the command ----------
def run(s, *args):
    return CliRunner().invoke(app, ["-s", s.name, "tune", *args])


def test_the_command_shows_the_check_and_what_to_type(make_server):
    s = make_server("main", props={"view-distance": "8"})
    put(s, "k.jar", fabric_jar("krypton"))
    out = run(s)
    assert out.exit_code == 0
    assert "Speed for 'main' (26.3 Fabric)" in out.output and "Chunk speed" not in out.output
    assert "[ok] Krypton: installed" in out.output and "[!] C2ME: not installed" in out.output       # the marks are not eaten as markup
    assert "[!] Lithium: not installed" in out.output and "[!] Very Many Players: not installed" in out.output
    assert "View distance 8: 289 chunks" in out.output and "mc -s main tune --apply" in out.output


def test_the_command_with_apply_installs_and_says_what_was_left_out(shop):
    shop.versions = {"krypton": release(), "c2me-fabric": {"version_type": "beta", "version_number": "9"}}
    out = run(shop.s, "--apply")
    assert out.exit_code == 0, out.output
    assert "[ok] Krypton: installed" in out.output
    assert "[!] C2ME left out" in out.output and "is a beta one" in out.output and "--prerelease" in out.output
    assert "[!] Noisium left out: no 26.3 Fabric build yet" in out.output
    assert shop.added == [["krypton"]]


def test_prerelease_alone_is_refused(make_server):
    s = make_server()
    out = run(s, "--prerelease")
    assert out.exit_code != 0 and "--prerelease goes with --apply" in str(out.exception)      # die() raises Fail; cli.run turns it into one line


def test_the_command_says_why_a_server_is_not_covered_exactly_once(make_server):
    s = make_server("plain", loader="vanilla", port=25570)
    for args in ((), ("--apply",)):
        out = run(s, *args)
        assert out.exit_code == 0 and out.output.count("Vanilla can't load mods") == 1, out.output
