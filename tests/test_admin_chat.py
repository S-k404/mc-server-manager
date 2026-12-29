"""`mc do` (the admin-action registry) and `mc chat` (live chat, sending, searching old and gzipped logs). Offline."""
import gzip
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mcctl import admin_actions, chat, core, countdown, game, players
from mcctl.cli import app
from mcctl.core import Fail


@pytest.fixture
def box(make_server, monkeypatch):
    """A running server whose console records every command it is sent."""
    s = make_server("a")
    w = SimpleNamespace(server=s, sent=[], replies={})
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: True)
    monkeypatch.setattr(core.Server, "accepting", lambda self: True)

    def run(self, command, wait=1.5, timeout=None):
        w.sent.append(command)
        return w.replies.get(command.split(" ")[0], w.replies.get(command, ""))

    monkeypatch.setattr(core.Server, "run", run)
    return w


# ---------- the registry ----------
def test_every_action_has_a_unique_key_a_group_and_a_label():
    keys = [a.key for a in admin_actions.ACTIONS]
    assert len(keys) == len(set(keys)) and all(a.group and a.label for a in admin_actions.ACTIONS)
    assert set(admin_actions.GROUPS) == {"World", "Players", "Lag", "Server"}


GOOD = {"day": [], "night": [], "clear": [], "rain": [], "thunder": [], "save": [], "freeze": [], "unfreeze": [],
        "heal": ["Steve"], "feed": ["Steve"], "gamemode": ["creative", "Steve"], "tp": ["Steve", "Alex"],
        "give": ["Steve", "diamond", "16"], "where": ["Steve"], "clear-inventory": ["Steve"], "count-entities": [],
        "clear-items": [], "broadcast": ["hello", "all"], "restart-in": ["30"]}


def test_the_test_covers_every_action():
    assert set(GOOD) == set(admin_actions.BY_KEY)


def test_every_action_builds_a_valid_command_from_good_input(box, monkeypatch):
    monkeypatch.setattr(countdown, "schedule", lambda s, action, seconds, **k: box.sent.append(f"countdown {action} {seconds}"))
    monkeypatch.setattr(game, "where", lambda s, name: {"x": 1.0, "y": 64.0, "z": -3.0, "dimension": "overworld"})
    box.replies["execute"] = "Test passed, count: 42"
    for key, words in GOOD.items():
        box.sent.clear()
        if key == "broadcast":
            words = ["hello all"]
        admin_actions.run(box.server, key, words)
        assert key == "where" or box.sent, key                              # something was sent (where reads instead)
        for command in box.sent:
            assert "\n" not in command and not command.startswith(" ")


def test_commands_are_the_documented_ones(box, monkeypatch):
    for key, words, expected in [("day", [], "time set day"), ("rain", [], "weather rain"), ("freeze", [], "tick freeze"),
                                 ("heal", ["Steve"], "effect give Steve minecraft:instant_health 1 10"),
                                 ("feed", ["Steve"], "effect give Steve minecraft:saturation 1 20"),
                                 ("gamemode", ["Creative", "Steve"], "gamemode creative Steve"), ("tp", ["Steve", "Alex"], "tp Steve Alex"),
                                 ("give", ["Steve", "Diamond"], "give Steve diamond 1"), ("clear-inventory", ["Steve"], "clear Steve"),
                                 ("clear-items", [], "kill @e[type=minecraft:item]"), ("broadcast", ["hi there"], "say hi there")]:
        box.sent.clear()
        admin_actions.run(box.server, key, words)
        assert box.sent[-1] == expected, key


def test_counting_entities_reads_the_servers_answer(box, capsys):
    box.replies["execute"] = "Test passed, count: 1234"
    assert admin_actions.run(box.server, "count-entities") == "1,234 entities besides players."
    box.replies["execute"] = "Test failed"
    assert "No entities" in admin_actions.run(box.server, "count-entities")


@pytest.mark.parametrize("key,words", [
    ("heal", ["Steve\nop Steve"]), ("heal", ["bad name"]), ("heal", ["@a"]), ("give", ["Steve", "diamond; op Steve"]),
    ("give", ["Steve", "diamond", "0"]), ("give", ["Steve", "diamond", "99999"]), ("give", ["Steve", "diamond", "lots"]),
    ("gamemode", ["godmode", "Steve"]), ("restart-in", ["1"]), ("restart-in", ["99999"]), ("broadcast", [""]),
    ("broadcast", ["x" * 300]), ("heal", []), ("day", ["extra"]), ("tp", ["Steve"])])
def test_bad_input_is_refused_before_anything_is_sent(box, key, words):
    with pytest.raises(Fail):
        admin_actions.run(box.server, key, words)
    assert box.sent == []


def test_a_control_character_in_a_message_cannot_become_a_second_command(box):
    admin_actions.run(box.server, "broadcast", ["hello\nop Steve"])
    assert box.sent == ["say hello op Steve"]                                    # the newline became a space


def test_an_unknown_action_says_so(box):
    with pytest.raises(Fail, match="mc do"):
        admin_actions.run(box.server, "explode", [])


def test_restart_in_needs_no_running_server(make_server, monkeypatch):
    s = make_server("b", port=25566)
    monkeypatch.setattr(core.Server, "up", lambda self, sessions=None: False)
    seen = []
    monkeypatch.setattr(countdown, "schedule", lambda srv, action, seconds, **k: seen.append((action, seconds)))
    admin_actions.run(s, "restart-in", ["45"])
    assert seen == [("restart", 45)]
    with pytest.raises(Fail):
        admin_actions.run(s, "day", [])                                           # an action that talks to the game does


def test_do_lists_and_runs(box):
    out = CliRunner().invoke(app, ["-s", "a", "do"]).output
    assert "Players" in out and "give PLAYER ITEM [COUNT]" in out and "(asks first)" in out
    r = CliRunner().invoke(app, ["-s", "a", "do", "heal", "Steve"])
    assert r.exit_code == 0 and box.sent == ["effect give Steve minecraft:instant_health 1 10"]


def test_a_dangerous_action_asks_first(box):
    r = CliRunner().invoke(app, ["-s", "a", "do", "clear-items"], input="n\n")
    assert r.exit_code != 0 and box.sent == []
    r = CliRunner().invoke(app, ["-s", "a", "do", "clear-items"], input="y\n")
    assert r.exit_code == 0 and box.sent == ["kill @e[type=minecraft:item]"]
    box.sent.clear()
    assert CliRunner().invoke(app, ["-s", "a", "do", "clear-items", "--yes"]).exit_code == 0 and len(box.sent) == 1


def test_bad_input_is_refused_before_the_question(box):
    r = CliRunner().invoke(app, ["-s", "a", "do", "clear-inventory", "bad name!"], input="y\n")
    assert r.exit_code != 0 and box.sent == []


def test_a_missing_player_is_chosen_from_the_online_ones_on_a_terminal(box, monkeypatch):
    from mcctl import cli
    monkeypatch.setattr(cli, "interactive", lambda: True)
    monkeypatch.setattr(players, "online", lambda s: ["Steve", "Alex"])
    r = CliRunner().invoke(app, ["-s", "a", "do", "heal"], input="2\n")
    assert r.exit_code == 0 and box.sent == ["effect give Alex minecraft:instant_health 1 10"]


def test_a_missing_player_without_a_terminal_shows_the_usage(box):
    r = CliRunner().invoke(app, ["-s", "a", "do", "heal"])
    assert r.exit_code != 0 and "mc do heal PLAYER" in str(r.exception)


def test_action_names_complete():
    from mcctl import cli
    assert cli.complete_actions("cl") == ["clear", "clear-inventory", "clear-items"]


# ---------- chat: reading ----------
LOG = ("[12:00:01] [Server thread/INFO]: Steve joined the game\n"
       "[12:00:05] [Server thread/INFO]: <Steve> hello everyone\n"
       "[12:00:09] [Server thread/INFO]: [Not Secure] <Alex> the build is DONE\n"
       "[12:00:10] [Server thread/INFO]: Alex lost connection: Disconnected\n"
       "[12:00:11] [Server thread/INFO]: Alex left the game\n")


def write_log(s, text=LOG):
    s.log_path.parent.mkdir(parents=True, exist_ok=True)
    s.log_path.write_text(text)


def test_recent_chat_joins_and_leaves(box):
    write_log(box.server)
    rows = chat.recent(box.server)
    assert [(k, t) for _, k, t in rows] == [("join", "Steve joined the game"), ("chat", "<Steve> hello everyone"),
                                            ("chat", "<Alex> the build is DONE"), ("leave", "Alex left the game")]
    assert len(chat.recent(box.server, 2)) == 2 and chat.recent(box.server, 2)[-1][1] == "leave"


def test_recent_without_a_log(box):
    assert chat.recent(box.server) == []


def test_follow_prints_new_lines_only_and_follows_a_replaced_log(box):
    write_log(box.server, LOG)
    got, ticks = [], []

    def sleeper(secs):
        ticks.append(1)
        n = len(ticks)
        if n == 2:                                                  # a new line arrives
            with open(box.server.log_path, "a") as f:
                f.write("[12:01:00] [Server thread/INFO]: <Steve> second\n")
        if n == 4:                                                  # the server restarts: a different, shorter latest.log
            box.server.log_path.unlink()
            write_log(box.server, "[12:05:00] [Server thread/INFO]: <Alex> after the restart\n")

    chat.follow(box.server, lambda *row: got.append(row[2]), stop=lambda: len(ticks) >= 7, sleep=sleeper)
    assert got == ["<Steve> second", "<Alex> after the restart"]       # nothing from before we started looking


# ---------- chat: sending ----------
def test_sending_builds_a_json_component_so_quotes_stay_text(box):
    line = chat.send(box.server, 'he said "hi" \\ and left')
    command = box.sent[-1]
    assert line == '[Admin] he said "hi" \\ and left' and command.startswith("tellraw @a ")
    component = json.loads(command[len("tellraw @a "):])
    assert component["text"] == line


def test_sending_cleans_and_limits(box):
    chat.send(box.server, "one\ntwo")
    assert json.loads(box.sent[-1][len("tellraw @a "):])["text"] == "[Admin] one two"
    for bad in ("", "   ", "x" * 300):
        with pytest.raises(Fail):
            chat.send(box.server, bad)


def test_the_command_sends(box):
    r = CliRunner().invoke(app, ["-s", "a", "chat", "--send", "server restarts soon"])
    assert r.exit_code == 0 and "[Admin] server restarts soon" in r.output and box.sent[-1].startswith("tellraw @a ")


# ---------- chat: searching ----------
def write_gz(s, name, text):
    folder = s.dir / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    with gzip.open(folder / name, "wt") as f:
        f.write(text)


@pytest.fixture
def history(box):
    s = box.server
    today = datetime.now()
    write_gz(s, "2026-01-02-1.log.gz", "[09:00:00] [Server thread/INFO]: <Old> the dragon was easy\n"
                                       "[09:05:00] [Server thread/INFO]: <Old> nothing here\n")
    write_gz(s, f"{today:%Y-%m-%d}-1.log.gz", "[01:00:00] [Server thread/INFO]: <Steve> found a DRAGON egg\n")
    write_log(s, "[12:00:05] [Server thread/INFO]: <Alex> dragon fight at noon\n"
                 "[12:00:06] [Server thread/INFO]: Alex issued server command: /dragon\n"
                 "[12:00:07] [Server thread/INFO]: <Alex> unrelated\n")
    (s.dir / "logs" / "broken.log.gz").write_bytes(b"not gzip at all")
    (s.dir / "logs" / "2026-01-03-1.log.gz").write_bytes(b"\x1f\x8b\x08\x00 half a file")        # damaged: skipped, the rest still counts
    return s


def test_search_reads_old_gzipped_logs_and_the_current_one(history):
    rows = chat.search(history, "dragon")
    assert [(r[1], r[2]) for r in rows] == [("Old", "the dragon was easy"), ("Steve", "found a DRAGON egg"), ("Alex", "dragon fight at noon")]
    assert rows[0][0] == datetime(2026, 1, 2, 9, 0, 0) and rows[0][0] < rows[1][0] < rows[2][0]       # oldest first


def test_search_only_finds_chat_not_commands(history):
    assert all(not r[2].startswith("Alex issued") for r in chat.search(history, "dragon"))


def test_search_also_finds_a_name(history):
    assert [r[1] for r in chat.search(history, "steve")] == ["Steve"]


def test_search_since_skips_old_days(history):
    rows = chat.search(history, "dragon", "2d")
    assert [r[1] for r in rows] == ["Steve", "Alex"] or [r[1] for r in rows] == ["Alex"]            # the January log is far outside 2 days
    assert "Old" not in [r[1] for r in rows]


def test_search_limit_keeps_the_newest(history):
    assert [r[1] for r in chat.search(history, "dragon", limit=1)] == ["Alex"]


@pytest.mark.parametrize("word", ["", "   "])
def test_search_needs_a_word(history, word):
    with pytest.raises(Fail):
        chat.search(history, word)


@pytest.mark.parametrize("since", ["soon", "5", "2 days", "-1d"])
def test_search_since_needs_a_real_duration(history, since):
    with pytest.raises(Fail):
        chat.search(history, "dragon", since)


def test_the_search_command(history):
    r = CliRunner().invoke(app, ["-s", "a", "chat", "--search", "dragon"])
    assert r.exit_code == 0 and "<Old> the dragon was easy" in r.output and "3 line(s)" in r.output
    assert "Nothing found" in CliRunner().invoke(app, ["-s", "a", "chat", "--search", "zzzzz"]).output


def test_a_huge_packed_log_is_cut_off_not_swallowed(box, monkeypatch):
    monkeypatch.setattr(chat, "GZ_MAX", 200)
    lines = "".join(f"[10:00:{i % 60:02d}] [Server thread/INFO]: <Bot> spam line number {i}\n" for i in range(500))
    write_gz(box.server, "2026-01-02-1.log.gz", lines)
    assert len(chat.search(box.server, "spam", limit=1000)) < 20
