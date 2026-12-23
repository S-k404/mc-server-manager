"""The cats: avatars x emotions x captions that fit together, the places and commands that pick the mood, and the switches that keep them away."""
import random
import threading

import pytest
from rich.console import Console
from rich.style import Style
from typer.testing import CliRunner

from mcctl import cat, cli, core, menubar, platform


def captions():
    return {text for e in cat.EMOTIONS.values() for text in e.captions}


def test_there_are_thousands_of_cats_built_from_avatars_emotions_and_captions():
    assert len(cat.AVATARS) >= 12 and len(cat.MOODS) >= 24
    arts = [art for art, _color, _mood in cat.everything()]
    assert len(arts) == cat.total() >= 3000 and len(set(arts)) == len(arts)            # every combination is a different cat
    assert len(captions()) >= 200 and "i did not push the creeper" in captions()
    for art in arts[::37]:
        assert any(text in art for text in captions()), art                             # a cat always says one of the captions


def test_the_cats_this_started_with_can_still_turn_up():
    assert cat.render("classic", "calm", "all quiet on the server") == " /\\_/\\\n( o.o )  all quiet on the server\n > ^ <"
    assert cat.render("classic", "happy", "good block, human") == " /\\_/\\\n( ^.^ )  good block, human\n > ^ <"
    assert cat.render("wave", "calm", "i did not push the creeper") == " /\\_/\\  /\n( o.o )/   i did not push the creeper\n > ^ <"
    walker = cat.render("walker", "silly", "bonk. (the villager)")
    assert walker.splitlines()[0] == "  |\\__/,|   (`\\" and walker.splitlines()[-1].endswith("bonk. (the villager)")
    assert "zzz... (the world is saving)" in cat.EMOTIONS["sleepy"].captions


def test_every_cat_is_plain_ascii_small_and_safe_to_print():
    for art, color, _mood in cat.everything():
        assert all(32 <= ord(c) < 127 or c == "\n" for c in art), art                   # tests/test_ascii.py's rule, for the generated ones too
        lines = art.splitlines()
        assert 3 <= len(lines) <= 4 and max(map(len, lines)) <= cat.MAX_WIDTH, art
        assert "[" not in art and "]" not in art                                        # Rich would read them as markup
        assert not any(line != line.rstrip() for line in lines)
    for name, mood in cat.EMOTIONS.items():
        Style.parse(mood.color)                                                         # a real Rich colour
        assert len(mood.captions) >= 8 and len(set(mood.captions)) == len(mood.captions), name
        assert len(mood.left) == len(mood.right) == len(mood.mouth) == 1 and len(mood.aura) <= 4, name
        for text in mood.captions:
            assert len(text) <= 30 and not any(c in text for c in "[]\"\\'{}"), text
    for lines in cat.AVATARS.values():
        assert 3 <= len(lines) <= 4 and sum("{t}" in line for line in lines) == 1 and "{a}" in lines[0]
        assert not any("[" in line or "]" in line for line in lines)
    console = Console(force_terminal=False, width=60, record=True)
    for art, color, _mood in list(cat.everything())[::7]:                               # through Rich's markup, none of it breaks
        cat.show_art(console, art, color)
    out = console.export_text()
    assert out.count("/\\_/\\") > 300 and "i did not push the creeper" in out


def test_every_avatar_can_wear_every_emotion_and_the_emotions_look_different():
    for avatar in cat.AVATARS:
        for mood in cat.MOODS:
            assert len(cat.fitting(avatar, mood)) >= 4, (avatar, mood)                  # even the walker has room for plenty of captions
    faces = {(e.left, e.right, e.mouth, e.aura) for e in cat.EMOTIONS.values()}
    assert len(faces) == len(cat.EMOTIONS)                                              # no two emotions look the same
    face = {mood: cat.render("classic", mood, "x") for mood in cat.MOODS}
    assert "zzZ" in face["sleepy"] and "( -.- )" in face["sleepy"] and "<3" in face["love"] and "( T.T )" in face["sad"]
    assert "( x.x )" in face["dead"] and "RIP" in face["dead"] and "( 8.8 )" in face["cool"] and "!" in face["alert"]
    assert "( #.o )" in cat.render("pirate", "calm", "x") and "( #.T )" in cat.render("pirate", "sad", "x")      # the patch stays
    assert "|o  o|" in cat.render("creeper", "calm", "x") and "|x  x|" in cat.render("creeper", "dead", "x")
    assert "><>" in cat.render("fish", "hungry", "x") and "(\")_(\")" in cat.render("sitting", "shy", "x")


def test_a_cat_says_what_suits_its_mood():
    assert not {"guarding the spawn", "no creepers detected"} & set(cat.EMOTIONS["sleepy"].captions)       # a sleeper never guards the spawn
    assert "dreaming of diamonds" in cat.EMOTIONS["sleepy"].captions and "dreaming of diamonds" not in cat.EMOTIONS["angry"].captions
    for art, _color, mood in cat.everything(("sleepy", "dead", "love")):
        assert ("zzZ" in art) == (mood == "sleepy") and ("RIP" in art) == (mood == "dead") and ("<3" in art) == (mood == "love"), art


def test_each_place_gets_cats_that_feel_right_and_the_same_luck_gives_the_same_cat():
    assert set(cat.WHERE["stopped"]) == {"sleepy", "bored", "calm", "shy"}
    assert set(cat.WHERE["crashed"]) == {"sad", "hurt", "dizzy", "dead", "scared", "worried"}
    assert set(cat.WHERE["starting"]) == {"curious", "excited", "alert", "surprised", "hungry"}
    assert "worried" in cat.WHERE["log"] and "proud" in cat.WHERE["quiet"] and set(cat.WHERE["free"]) == set(cat.MOODS)
    assert not set(cat.WHERE["crashed"]) & set(cat.WHERE["stopped"])                                      # a crash is never sleepy, a rest never sad
    for where, moods in cat.WHERE.items():
        assert set(moods) <= set(cat.MOODS)
        for i in range(300):
            avatar, mood, caption = cat.choose(moods, i / 300)
            assert mood in moods and avatar in cat.AVATARS and caption in cat.fitting(avatar, mood), where
    assert cat.pick("quiet", 0.3) == cat.pick("quiet", 0.3) and cat.pick("quiet", 0.0) != cat.pick("quiet", 0.99)
    assert len({cat.pick("free", i / 500) for i in range(500)}) > 400                                     # luck spreads over the whole set
    assert len({cat.choose(cat.WHERE["free"], i / 500)[0] for i in range(500)}) == len(cat.AVATARS)      # and over every avatar
    assert len({cat.choose(cat.WHERE["free"], i / 500)[1] for i in range(500)}) == len(cat.MOODS)         # and every mood
    for luck in (-1, 0, 0.5, 0.9999999999, 1, 7):                                                         # no number breaks it
        assert cat.pick("stopped", luck)


def test_a_command_picks_how_its_cat_feels():
    assert cli.CAT_AFTER == set(cat.COMMAND_MOODS) and {"start", "stop", "backup", "doctor", "menubar", "game"} <= cli.CAT_AFTER
    for command, moods in cat.COMMAND_MOODS.items():
        assert set(moods) <= set(cat.MOODS), command
    assert "sleepy" in cat.COMMAND_MOODS["stop"] and "proud" in cat.COMMAND_MOODS["backup"]
    assert not set(cat.COMMAND_MOODS["stop"]) & {"excited", "party"} and not set(cat.COMMAND_MOODS["start"]) & {"sleepy", "dead"}
    seen = set()
    for i in range(200):
        console = Console(force_terminal=False, width=60, record=True)
        seen.add(cat.show(console, cat.COMMAND_MOODS["backup"], rng=random.Random(i))[1])
    assert seen == set(cat.COMMAND_MOODS["backup"])


def test_a_small_cat_for_the_end_of_a_notification():
    seen = {cat.tiny(rng=random.Random(i)) for i in range(3000)}
    assert len(seen) > 500
    for line in seen:
        assert 8 <= len(line) <= 40 and all(32 <= ord(c) < 127 for c in line), line
        assert not any(c in line for c in '[]"\\'), line                               # safe for AppleScript and Rich
    face, caption = cat.tiny("sleepy", random.Random(1)).split(" ", 1)
    assert "-" in face and caption in cat.EMOTIONS["sleepy"].captions
    assert cat.tiny(("grumpy", "angry"), random.Random(2)).split(" ", 1)[1] in cat.EMOTIONS["grumpy"].captions + cat.EMOTIONS["angry"].captions
    assert cat.tiny("sad", random.Random(3)).split(" ", 1)[0].count("T") == 2


def test_good_news_sometimes_comes_with_a_cat_that_feels_the_same_way_and_bad_news_never(monkeypatch):
    notes, asked = [], []
    monkeypatch.setattr(platform, "notify", lambda title, message: notes.append(message))
    monkeypatch.setattr(cat, "tiny", lambda mood=None, rng=random: asked.append(mood) or "=^.^= meow")

    def run(action, message, roll, cats_on=True):
        monkeypatch.setattr(menubar, "perform", lambda a, b="", c="now", m=message: m)
        monkeypatch.setattr(menubar.random, "random", lambda: roll)
        monkeypatch.setattr(cat, "wanted", lambda: cats_on)
        notes.clear()
        done = threading.Event()
        menubar.run_async(action, "main", done=lambda msg: done.set())
        assert done.wait(5)
        return notes[:]
    assert run("start", "'main' is up on port 25565.", 0.1) == ["'main' is up on port 25565.  =^.^= meow"]
    assert asked[-1] == menubar.CAT_NOTES["start"] and "excited" in asked[-1]
    assert run("stop", "'main' stopped.", 0.1) == ["'main' stopped.  =^.^= meow"] and "sleepy" in asked[-1]
    assert run("start", "'main' is up on port 25565.", 0.9) == ["'main' is up on port 25565."]            # most of the time: no cat
    assert run("start", "'main' is up on port 25565.", 0.1, cats_on=False) == ["'main' is up on port 25565."]
    assert run("start", menubar.Failed("Port 25565 is in use."), 0.1) == ["Port 25565 is in use."]       # never on a problem
    assert run("set", "main: View distance = 9 Restart to apply.", 0.1) == ["main: View distance = 9 Restart to apply."]
    assert run("backup", "backed up", 0.1) == ["backed up  =^.^= meow"] and "proud" in asked[-1]
    for action, moods in menubar.CAT_NOTES.items():
        assert set(moods) <= set(cat.MOODS), action


def test_mc_cat_is_a_gallery_and_can_be_asked_for_a_mood_or_an_avatar():
    runner = CliRunner()
    result = runner.invoke(cli.app, ["cat", "all"])
    assert result.exit_code == 0 and f"{cat.total()} different cats" in result.output
    assert result.output.count("\n") < 400                                                                # a gallery, not thousands of cats
    for name in list(cat.AVATARS) + list(cat.MOODS):
        assert name in result.output
    assert "zzZ" in result.output and "RIP" in result.output and "|\\---/|" in result.output and "(((^_(((/(((_/" in result.output
    result = runner.invoke(cli.app, ["cat", "sleepy"])
    assert result.exit_code == 0 and "zzZ" in result.output
    result = runner.invoke(cli.app, ["cat", "pirate"])
    assert result.exit_code == 0 and "( #." in result.output
    result = runner.invoke(cli.app, ["cat", "dragon"])
    message = str(result.exception)
    assert result.exit_code != 0 and "No such cat" in message and "sleepy" in message and "pirate" in message
    assert runner.invoke(cli.app, ["cat"]).exit_code == 0
    assert cat.CHANCE == pytest.approx(0.18) and cat.CHANCE > 0.12


def test_the_switches_still_keep_the_cats_away(monkeypatch):
    monkeypatch.delenv("MC_NO_CAT", raising=False)
    assert cat.wanted() is True
    core.save_setting("cats", False)
    assert cat.wanted() is False
    core.save_setting("cats", True)
    monkeypatch.setenv("MC_NO_CAT", "1")
    assert cat.wanted() is False


def test_new_avatars_and_frequency_controls():
    runner = CliRunner()
    for av in ("gamer", "curled", "peeking", "partyhat", "detective", "coffee"):
        res = runner.invoke(cli.app, ["cat", av])
        assert res.exit_code == 0
    assert runner.invoke(cli.app, ["cat", "often"]).exit_code == 0
    assert core.setting("cat_chance") == 0.5
    assert runner.invoke(cli.app, ["cat", "always"]).exit_code == 0
    assert core.setting("cat_chance") == 1.0
    assert runner.invoke(cli.app, ["cat", "normal"]).exit_code == 0
    assert core.setting("cat_chance") == pytest.approx(0.18)
    multi = runner.invoke(cli.app, ["cat", "3"])
    assert multi.exit_code == 0 and multi.output.count("\n") >= 6
